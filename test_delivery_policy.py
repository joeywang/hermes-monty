"""Replay delivery-policy fixtures through the real Monty worker and as a host function."""
import copy
import importlib.util
import itertools
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent
POLICY = ROOT / 'examples/delivery_policy.py'
HEAD = 'a' * 40
OLD = 'b' * 40
NOW = 1_800_000_000

spec = importlib.util.spec_from_file_location('hermes_monty_plugin', ROOT / '__init__.py')
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def facts(**changes):
    """An open PR whose current head passed CI and review. Override with ci__status='pending'."""
    data = {
        'policy_version': 1, 'now': NOW, 'max_age_seconds': 900,
        'pr': {'number': 7, 'state': 'open', 'draft': False, 'mergeable': 'clean',
               'head_sha': HEAD, 'observed_at': NOW - 10},
        'ci': {'status': 'success', 'head_sha': HEAD, 'complete': True, 'failed': [],
               'observed_at': NOW - 10},
        'review': {'status': 'approved', 'head_sha': HEAD, 'complete': True, 'unresolved': 0,
                   'observed_at': NOW - 10},
        'merge_authorization': None,
    }
    for path, value in changes.items():
        *parents, key = path.split('__')
        target = data
        for parent in parents:
            target = target[parent]
        target[key] = value
    return data


def in_monty(data):
    reply = json.loads(plugin.handle({'code': POLICY.read_text(), 'data': data}))
    if 'error' in reply:
        raise AssertionError(reply)
    return reply['result']


def host_function():
    scope = {}
    source = POLICY.read_text()
    if not source.endswith('\ndecide(data)\n'):
        raise AssertionError('policy must end by evaluating decide(data)')
    exec(compile(source.removesuffix('decide(data)\n'), str(POLICY), 'exec'), scope)
    return scope['decide']


HOST_DECIDE = host_function()


def in_host(data):
    return HOST_DECIDE(copy.deepcopy(data))


class DeliveryPolicyTest(unittest.TestCase):
    def decide(self, data):
        result = in_monty(data)
        self.assertEqual(result, in_monty(data), 'a fresh worker must repeat the decision')
        self.assertEqual(result, in_host(data), 'Monty and host must agree')
        return result

    def test_pending_ci_with_approved_review_waits_for_ci(self):
        got = self.decide(facts(ci__status='pending'))
        self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                         ('verifying', ['wait_for_ci'], 'external'))

    def test_failed_ci_and_requested_changes_become_one_revision(self):
        got = self.decide(facts(ci__status='failure', ci__failed=['lint'],
                                review__status='changes_requested'))
        self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                         ('revision_required', ['revise'], 'implementer'))
        self.assertEqual(got['reasons'], ['ci_failed', 'changes_requested'])

    def test_green_current_head_requests_merge_authorization_only(self):
        got = self.decide(facts())
        self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                         ('awaiting_merge_authorization', ['request_merge_authorization'], 'human'))

    def test_unusable_evidence_requests_refresh(self):
        cases = {
            'ci missing': ({'ci': None}, 'ci_missing'),
            'ci stale': ({'ci__observed_at': NOW - 901}, 'ci_stale'),
            'ci from the future': ({'ci__observed_at': NOW + 1}, 'ci_stale'),
            'ci undated': ({'ci__observed_at': None}, 'ci_stale'),
            'ci truncated': ({'ci__complete': False}, 'ci_incomplete'),
            'ci late success for previous head': ({'ci__head_sha': OLD}, 'ci_wrong_head'),
            'ci late failure for previous head': (
                {'ci__head_sha': OLD, 'ci__status': 'failure'}, 'ci_wrong_head'),
            'ci unknown status': ({'ci__status': 'UNKNOWN'}, 'ci_unknown_status'),
            'review missing': ({'review': None}, 'review_missing'),
            'review stale': ({'review__observed_at': NOW - 901}, 'review_stale'),
            'review truncated': ({'review__complete': False}, 'review_incomplete'),
            'review of previous head': ({'review__head_sha': OLD}, 'review_wrong_head'),
            'review unknown status': ({'review__status': 'lgtm'}, 'review_unknown_status'),
            'review thread count missing': ({'review__unresolved': None}, 'review_unknown_threads'),
            'review thread count boolean': ({'review__unresolved': False}, 'review_unknown_threads'),
            'pr missing': ({'pr': None}, 'pr_missing'),
            'pr stale': ({'pr__observed_at': NOW - 901}, 'pr_stale'),
            'pr head missing': ({'pr__head_sha': None}, 'pr_head_missing'),
            'pr state unknown': ({'pr__state': 'OPEN?'}, 'pr_unknown_state'),
            'pr draft unknown': ({'pr__draft': None}, 'pr_unknown_draft'),
            'pr mergeability unknown': ({'pr__mergeable': 'unknown'}, 'pr_unknown_mergeability'),
            'clock missing': ({'now': None}, 'clock_missing'),
            'age limit missing': ({'max_age_seconds': None}, 'clock_missing'),
        }
        for name, (changes, missing) in cases.items():
            with self.subTest(name):
                got = self.decide(facts(**changes))
                self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                                 ('evidence_required', ['refresh_evidence'], 'host'))
                self.assertIn(missing, got['missing_evidence'])

    def test_evidence_at_the_age_limit_is_still_usable(self):
        got = self.decide(facts(ci__observed_at=NOW - 900))
        self.assertEqual(got['phase'], 'awaiting_merge_authorization')
        self.assertEqual(got['missing_evidence'], [])

    def test_a_current_failure_is_actionable_even_when_other_evidence_is_missing(self):
        got = self.decide(facts(ci__status='failure', ci__complete=False, review=None))
        self.assertEqual((got['phase'], got['reasons']), ('revision_required', ['ci_failed']))
        self.assertEqual(got['missing_evidence'], ['ci_incomplete', 'review_missing'])

    def test_pending_ci_and_review_are_reported_together(self):
        got = self.decide(facts(ci__status='pending', review__status='pending'))
        self.assertEqual((got['phase'], got['next_actions']),
                         ('verifying', ['wait_for_ci', 'obtain_review']))
        self.assertEqual(got['owner'], 'external')

    def test_review_pending_alone_belongs_to_the_reviewer(self):
        got = self.decide(facts(review__status='pending'))
        self.assertEqual((got['next_actions'], got['owner']), (['obtain_review'], 'reviewer'))

    def test_unresolved_threads_and_conflicts_need_revision(self):
        got = self.decide(facts(review__unresolved=2, pr__mergeable='conflicting'))
        self.assertEqual((got['phase'], got['reasons']),
                         ('revision_required', ['unresolved_threads', 'merge_conflict']))

    def test_a_green_draft_must_be_marked_ready_first(self):
        got = self.decide(facts(pr__draft=True))
        self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                         ('draft', ['mark_ready_for_review'], 'implementer'))

    def test_authorization_counts_only_for_the_current_head(self):
        got = self.decide(facts(merge_authorization={'head_sha': HEAD}))
        self.assertEqual((got['phase'], got['next_actions'], got['owner']),
                         ('merge_authorized', ['merge'], 'host'))
        for old in ({'head_sha': OLD}, {}, True, 'yes'):
            with self.subTest(old):
                got = self.decide(facts(merge_authorization=old))
                self.assertEqual(got['next_actions'], ['request_merge_authorization'])

    def test_authorization_never_overrides_the_gates(self):
        granted = {'head_sha': HEAD}
        for changes in ({'ci__status': 'pending'}, {'ci__status': 'failure'}, {'ci': None},
                        {'review__status': 'pending'}, {'pr__draft': True}):
            with self.subTest(changes):
                got = self.decide(facts(merge_authorization=granted, **changes))
                self.assertNotIn('merge', got['next_actions'])

    def test_finished_pull_requests_need_no_ci_or_review(self):
        for state in ('merged', 'closed'):
            with self.subTest(state):
                got = self.decide(facts(pr__state=state, ci=None, review=None))
                self.assertEqual((got['phase'], got['next_actions'], got['owner']), (state, [], None))

    def test_unsupported_policy_version_is_refused(self):
        for version in (2, '1', True, None):
            with self.subTest(version):
                got = self.decide(facts(policy_version=version))
                self.assertEqual((got['phase'], got['next_actions']),
                                 ('unsupported_policy', ['update_host_or_policy']))

    def test_malformed_facts_never_reach_a_merge_decision(self):
        for data in (None, [], 'x', {}, {'policy_version': 1}, facts(pr=[]), facts(ci='success')):
            with self.subTest(data):
                self.assertIn(self.decide(data)['phase'], ('unsupported_policy', 'evidence_required'))

    def test_every_decision_names_its_policy_and_head(self):
        got = self.decide(facts())
        self.assertEqual((got['policy_version'], got['head_sha']), (1, HEAD))

    def test_no_combination_reaches_merge_without_every_gate(self):
        # Host only: the fixtures above establish that Monty agrees.
        reached = 0
        for ci, ci_head, full, review, threads, draft, clean, grant in itertools.product(
                ('success', 'failure', 'pending', 'UNKNOWN'), (HEAD, OLD), (True, False),
                ('approved', 'changes_requested', 'pending', None), (0, 1, None), (False, True, None),
                ('clean', 'conflicting', 'unknown'), (None, {'head_sha': OLD}, {'head_sha': HEAD})):
            got = HOST_DECIDE(facts(
                ci__status=ci, ci__head_sha=ci_head, ci__complete=full, review__status=review,
                review__unresolved=threads, pr__draft=draft, pr__mergeable=clean,
                merge_authorization=grant))
            gates = (ci, ci_head, full, review, threads, draft, clean) == (
                'success', HEAD, True, 'approved', 0, False, 'clean')
            asks = 'request_merge_authorization' in got['next_actions']
            merges = 'merge' in got['next_actions']
            self.assertEqual(asks or merges, gates)
            self.assertEqual(merges, gates and grant == {'head_sha': HEAD})
            reached += gates
        self.assertEqual(reached, 3)


if __name__ == '__main__':
    unittest.main()

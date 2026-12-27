"""Turn recorded GitHub responses into delivery-policy facts. No network access."""
import importlib.util
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parent
HEAD, OLD, NOW = 'a' * 40, 'b' * 40, 1_800_000_000
PROFILE = {
    'repository': 'octo/app', 'event': 'pull_request', 'reviewers': ['lead'],
    'required': [['CI', 'Unit'], ['CI', 'E2E']], 'required_if_present': [['Contracts', 'Contracts']],
    'exempt_paths': ['docs/*', '*.md'],
}

spec = importlib.util.spec_from_file_location('collect_github', ROOT / 'examples/collect_github.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)
decide = runpy.run_path(str(ROOT / 'examples/delivery_policy.py'), init_globals={'data': None})['decide']


def check(name, conclusion='SUCCESS', workflow='CI', event='pull_request', number=1, suite='COMPLETED'):
    return {'__typename': 'CheckRun', 'databaseId': number, 'name': name,
            'status': 'COMPLETED' if conclusion else 'IN_PROGRESS', 'conclusion': conclusion,
            'checkSuite': {'status': suite, 'workflowRun': {'event': event, 'workflow': {'name': workflow}}}}


def review(body='', state='COMMENTED', head=HEAD, author='lead', association='MEMBER'):
    return {'state': state, 'body': body, 'authorAssociation': association,
            'author': {'login': author}, 'commit': {'oid': head}}


def page(nodes, more=False):
    return {'pageInfo': {'hasNextPage': more}, 'nodes': nodes}


PASS = review('Reviewed the diff.\n\nVerdict: PASS\n')
GREEN = [check('Unit'), check('E2E')]


def pull(checks=GREEN, reviews=(PASS,), threads=(), commit=HEAD, more=(), files=('src/app.js',),
         change='MODIFIED', **changes):
    data = {'number': 7, 'state': 'OPEN', 'isDraft': False, 'mergeable': 'MERGEABLE',
            'headRefOid': HEAD, 'author': {'login': 'lead'},
            'files': page([{'path': path, 'changeType': change} for path in files], 'files' in more),
            'reviews': page(list(reviews), 'reviews' in more),
            'reviewThreads': page([{'isResolved': done} for done in threads], 'threads' in more),
            'commits': {'nodes': [{'commit': {'oid': commit, 'statusCheckRollup': {
                'contexts': page(list(checks), 'checks' in more)}}}]}}
    data.update(changes)
    return data


class CollectorTest(unittest.TestCase):
    def outcome(self, **changes):
        facts = collector.build_facts(pull(**changes), PROFILE, NOW)
        return facts, decide(facts)

    def test_green_reviewed_pull_request_asks_for_authorization(self):
        facts, got = self.outcome()
        self.assertEqual(got['next_actions'], ['request_merge_authorization'])
        self.assertIsNone(facts['merge_authorization'])

    def test_required_checks(self):
        cases = {
            'failed': ([check('Unit', 'FAILURE'), check('E2E', 'SKIPPED')], 'failure', False),
            'timed out': ([check('Unit', 'TIMED_OUT'), check('E2E')], 'failure', True),
            'running': ([check('Unit'), check('E2E', None)], 'pending', True),
            'not created while workflow runs': ([check('Unit', None, suite='IN_PROGRESS')], 'pending', True),
            'never created': ([check('Unit')], 'success', False),
            'skipped': ([check('Unit'), check('E2E', 'SKIPPED')], 'success', False),
            'cancelled': ([check('Unit'), check('E2E', 'CANCELLED')], 'success', False),
            'unrecognised conclusion': ([check('Unit'), check('E2E', 'NEW')], 'success', False),
            'same name in another workflow': ([check('Unit'), check('E2E', workflow='Other')], 'success', False),
            'manual run may omit tests': ([check('Unit'), check('E2E', event='workflow_dispatch')], 'success', False),
            'newer rerun passed': ([check('Unit'), check('E2E', number=9), check('E2E', 'FAILURE')], 'success', True),
            'newer rerun failed': ([check('Unit'), check('E2E'), check('E2E', 'FAILURE', number=9)], 'failure', True),
            'conditional check failed': (GREEN + [check('Contracts', 'FAILURE', 'Contracts')], 'failure', True),
            'conditional check skipped': (GREEN + [check('Contracts', 'SKIPPED', 'Contracts')], 'success', False),
            'advisory check failed': (GREEN + [check('Style', 'FAILURE', 'Style')], 'success', True),
            'commit status ignored': (GREEN + [{'__typename': 'StatusContext'}], 'success', True),
            'no checks': ([], 'success', False),
        }
        for name, (checks, status, complete) in cases.items():
            with self.subTest(name):
                facts, got = self.outcome(checks=checks)
                self.assertEqual((facts['ci']['status'], facts['ci']['complete']), (status, complete))
                passed = status == 'success' and complete
                self.assertEqual(got['phase'] == 'awaiting_merge_authorization', passed)

    def test_problem_checks_are_named(self):
        facts, _ = self.outcome(checks=[check('Unit', 'FAILURE')])
        self.assertEqual(facts['ci']['failed'], ['CI / Unit'])
        self.assertEqual(facts['ci']['not_run'], ['CI / E2E'])

    def test_documentation_only_changes_do_not_need_checks_that_never_ran(self):
        docs = ['docs/a/b.json', 'src/README.md']
        skipped = [check('Unit'), check('E2E', 'SKIPPED')]
        cases = {
            'documentation': ({'files': docs}, 'awaiting_merge_authorization'),
            'still needs review': ({'files': docs, 'reviews': []}, 'verifying'),
            'one code file': ({'files': docs + ['src/app.js']}, 'evidence_required'),
            'similar directory': ({'files': ['src/docs/app.js']}, 'evidence_required'),
            'no files listed': ({'files': []}, 'evidence_required'),
            'file list truncated': ({'files': docs, 'more': ['files']}, 'evidence_required'),
            'renamed from an unknown path': ({'files': docs, 'change': 'RENAMED'}, 'evidence_required'),
            'a check that ran and failed': (
                {'files': docs, 'checks': [check('Unit', 'FAILURE')]}, 'revision_required'),
            'a check that was skipped': ({'files': docs, 'checks': skipped}, 'evidence_required'),
        }
        for name, (changes, phase) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.outcome(**{'checks': [], **changes})[1]['phase'], phase)
        facts, _ = self.outcome(checks=[], files=docs)
        self.assertEqual(facts['ci']['exempt'], ['CI / Unit', 'CI / E2E'])

    def test_exemption_is_off_unless_the_profile_asks_for_it(self):
        profile = {key: value for key, value in PROFILE.items() if key != 'exempt_paths'}
        facts = collector.build_facts(pull(checks=[], files=['docs/a.md']), profile, NOW)
        self.assertEqual(decide(facts)['phase'], 'evidence_required')

    def test_review_records(self):
        cases = {
            'none': ([], 'pending'),
            'pass with notes': ([review('**Verdict:** `PASS_WITH_NOTES`')], 'approved'),
            'inconclusive': ([review('Verdict: INCONCLUSIVE')], 'pending'),
            'changes requested': ([review('Verdict: CHANGES_REQUESTED')], 'changes_requested'),
            'a pass cannot outvote a block': ([review('Verdict: CHANGES_REQUESTED'), PASS], 'changes_requested'),
            'previous commit': ([review('Verdict: PASS', head=OLD)], 'pending'),
            'commit unknown': ([dict(PASS, commit=None)], 'pending'),
            'old block, new pass': ([review('Verdict: CHANGES_REQUESTED', head=OLD), PASS], 'approved'),
            'unlisted reviewer': ([review('Verdict: PASS', author='bot')], 'pending'),
            'deleted reviewer': ([dict(PASS, author=None)], 'pending'),
            'free-form verdict': ([PASS, review('**Verdict: Hold approval.** Still broken')], 'UNKNOWN'),
            'negated pass': ([review('Verdict: PASS is not justified')], 'UNKNOWN'),
            'template left unfilled': ([review('Verdict: PASS | CHANGES_REQUESTED')], 'UNKNOWN'),
            'quoted verdict': ([review('> Verdict: PASS')], 'pending'),
            'two verdicts': ([review('Verdict: PASS\nVerdict: CHANGES_REQUESTED')], 'changes_requested'),
            'comment without a verdict': ([review('Looks good')], 'pending'),
            'formal approval': ([review(state='APPROVED', author='peer')], 'approved'),
            'formal approval by outsider': ([review(state='APPROVED', author='x', association='NONE')], 'pending'),
            'formal change request': ([PASS, review(state='CHANGES_REQUESTED', author='peer')], 'changes_requested'),
            'dismissed': ([review('Verdict: PASS', state='DISMISSED')], 'pending'),
            'unsubmitted': ([review('Verdict: PASS', state='PENDING')], 'pending'),
        }
        for name, (reviews, status) in cases.items():
            with self.subTest(name):
                facts, got = self.outcome(reviews=reviews)
                self.assertEqual(facts['review']['status'], status)
                self.assertEqual(got['phase'] == 'awaiting_merge_authorization', status == 'approved')

    def test_unresolved_threads_are_counted(self):
        facts, got = self.outcome(threads=[True, False, False])
        self.assertEqual(facts['review']['unresolved'], 2)
        self.assertEqual(got['reasons'], ['unresolved_threads'])

    def test_truncated_or_mismatched_responses_need_refresh(self):
        for changes, missing in (({'more': ['checks']}, 'ci_incomplete'),
                                 ({'more': ['reviews']}, 'review_incomplete'),
                                 ({'more': ['threads']}, 'review_incomplete'),
                                 ({'commit': OLD}, 'ci_wrong_head'),
                                 ({'mergeable': 'UNKNOWN'}, 'pr_unknown_mergeability')):
            with self.subTest(missing=missing, changes=changes):
                _, got = self.outcome(**changes)
                self.assertEqual(got['next_actions'], ['refresh_evidence'])
                self.assertIn(missing, got['missing_evidence'])

    def test_finished_pull_request(self):
        self.assertEqual(self.outcome(state='MERGED')[1]['phase'], 'merged')

    def test_collection_only_reads(self):
        self.assertTrue(collector.QUERY.lstrip().startswith('query('))
        self.assertNotIn('mutation', collector.QUERY)


if __name__ == '__main__':
    unittest.main()

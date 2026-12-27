# Delivery policy v1: open pull request -> merge decision.
# Input is `data`; see README. The result is advice, never permission to act.
def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def problems(name, item, head, now, max_age):
    if not isinstance(item, dict):
        return [name + '_missing']
    found = []
    seen = item.get('observed_at')
    if not is_int(seen) or seen > now or now - seen > max_age:
        found.append(name + '_stale')
    if name != 'pr':
        if item.get('head_sha') != head:
            found.append(name + '_wrong_head')
        if item.get('complete') is not True:
            found.append(name + '_incomplete')
    return found


def decide(facts):
    head = None

    def answer(phase, actions, owner, reasons, missing):
        return {'policy_version': 1, 'head_sha': head, 'phase': phase, 'next_actions': actions,
                'owner': owner, 'reasons': reasons, 'missing_evidence': missing}

    def refresh(missing):
        return answer('evidence_required', ['refresh_evidence'], 'host', ['evidence_unusable'], missing)

    version = facts.get('policy_version') if isinstance(facts, dict) else None
    if not is_int(version) or version != 1:
        return answer('unsupported_policy', ['update_host_or_policy'], 'host', ['policy_version'], [])

    now = facts.get('now')
    max_age = facts.get('max_age_seconds')
    if not is_int(now) or not is_int(max_age) or max_age < 0:
        return refresh(['clock_missing'])

    # Without a trustworthy PR and head, no other evidence can be interpreted.
    pr = facts.get('pr')
    missing = problems('pr', pr, None, now, max_age)
    if missing:
        return refresh(missing)
    head = pr.get('head_sha')
    if not isinstance(head, str) or not head:
        head = None
        return refresh(['pr_head_missing'])
    state = pr.get('state')
    if state == 'merged' or state == 'closed':
        return answer(state, [], None, ['pr_' + state], [])
    if state != 'open':
        return refresh(['pr_unknown_state'])

    ci = facts.get('ci')
    review = facts.get('review')
    ci_bad = problems('ci', ci, head, now, max_age)
    review_bad = problems('review', review, head, now, max_age)
    # A truncated list can hide a failure, but cannot undo one already seen.
    ci_status = ci.get('status') if ci_bad in ([], ['ci_incomplete']) else None
    review_status = review.get('status') if review_bad in ([], ['review_incomplete']) else None
    unresolved = review.get('unresolved') if review_status is not None else None

    missing = ci_bad + review_bad
    if not ci_bad and ci_status not in ('success', 'failure', 'pending'):
        missing.append('ci_unknown_status')
    if not review_bad and review_status not in ('approved', 'changes_requested', 'pending'):
        missing.append('review_unknown_status')
    if not review_bad and (not is_int(unresolved) or unresolved < 0):
        missing.append('review_unknown_threads')
    if not isinstance(pr.get('draft'), bool):
        missing.append('pr_unknown_draft')
    if pr.get('mergeable') not in ('clean', 'conflicting'):
        missing.append('pr_unknown_mergeability')

    reasons = []
    if ci_status == 'failure':
        reasons.append('ci_failed')
    if review_status == 'changes_requested':
        reasons.append('changes_requested')
    if is_int(unresolved) and unresolved > 0:
        reasons.append('unresolved_threads')
    if pr.get('mergeable') == 'conflicting':
        reasons.append('merge_conflict')
    if reasons:
        return answer('revision_required', ['revise'], 'implementer', reasons, missing)
    if missing:
        return refresh(missing)

    if pr['draft'] and ci_status == 'success':
        return answer('draft', ['mark_ready_for_review'], 'implementer', ['pr_is_draft'], [])
    if ci_status == 'pending' and review_status == 'pending':
        return answer('verifying', ['wait_for_ci', 'obtain_review'], 'external', ['ci_pending', 'review_pending'], [])
    if ci_status == 'pending':
        return answer('verifying', ['wait_for_ci'], 'external', ['ci_pending'], [])
    if review_status == 'pending':
        return answer('verifying', ['obtain_review'], 'reviewer', ['review_pending'], [])

    grant = facts.get('merge_authorization')
    if isinstance(grant, dict) and grant.get('head_sha') == head:
        return answer('merge_authorized', ['merge'], 'host', ['authorized_for_current_head'], [])
    return answer('awaiting_merge_authorization', ['request_merge_authorization'], 'human',
                  ['checks_and_review_passed'], [])


decide(data)

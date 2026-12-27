"""Read one repository's pull requests and print the delivery policy's advice. Never writes to GitHub.

Usage: collect_github.py PROFILE.json [PR_NUMBER ...]   (default: open pull requests)
"""
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

FIELDS = '''number state isDraft mergeable headRefOid
files(first: 100) { pageInfo { hasNextPage } nodes { path changeType } }
reviews(first: 100) { pageInfo { hasNextPage }
  nodes { state body authorAssociation author { login } commit { oid } } }
reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { isResolved } }
commits(last: 1) { nodes { commit { oid statusCheckRollup { contexts(first: 100) {
  pageInfo { hasNextPage } nodes { __typename ... on CheckRun { databaseId name status conclusion
    checkSuite { status workflowRun { event workflow { name } } } } } } } } } }'''
QUERY = '''query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { %s } } }''' % FIELDS

FAILED = {'FAILURE', 'TIMED_OUT', 'STARTUP_FAILURE'}
VERDICTS = {'PASS': 'approved', 'PASS_WITH_NOTES': 'approved',
            'CHANGES_REQUESTED': 'changes_requested', 'INCONCLUSIVE': 'pending'}
VERDICT_LINE = re.compile(r'^[ \t*_#`]*verdict\b[ \t*_`]*:(.*)$', re.IGNORECASE | re.MULTILINE)


def only_exempt_paths(files, profile):
    # A rename reports only its new path, so it could hide a code change.
    return bool(files['nodes']) and not files['pageInfo']['hasNextPage'] and all(
        item['changeType'] != 'RENAMED'
        and any(fnmatchcase(item['path'], pattern) for pattern in profile.get('exempt_paths', []))
        for item in files['nodes'])


def ci_facts(commit, profile, exempted):
    contexts = (commit.get('statusCheckRollup') or {}).get('contexts') or {'nodes': [], 'pageInfo': {}}
    latest, running = {}, set()
    for item in contexts['nodes']:
        run = (item.get('checkSuite') or {}).get('workflowRun')
        # Other triggers, such as a manual run, may pass without running the tests.
        if not run or run['event'] != profile['event']:
            continue
        workflow = run['workflow']['name']
        key = (workflow, item['name'])
        if key not in latest or item['databaseId'] > latest[key]['databaseId']:
            latest[key] = item
        if item['checkSuite']['status'] != 'COMPLETED':
            running.add(workflow)

    wanted = [tuple(key) for key in profile['required']]
    wanted += [tuple(key) for key in profile['required_if_present'] if tuple(key) in latest]
    failed, pending, not_run, exempt = [], [], [], []
    for key in wanted:
        item = latest.get(key)
        label = ' / '.join(key)
        if item is None:
            (pending if key[0] in running else exempt if exempted else not_run).append(label)
        elif item['status'] != 'COMPLETED':
            pending.append(label)
        elif item['conclusion'] in FAILED:
            failed.append(label)
        elif item['conclusion'] != 'SUCCESS':  # skipped and cancelled checks prove nothing
            not_run.append(label)
    return {'status': 'failure' if failed else 'pending' if pending else 'success',
            'head_sha': commit['oid'], 'failed': failed, 'pending': pending, 'not_run': not_run, 'exempt': exempt,
            'complete': not not_run and contexts['pageInfo'].get('hasNextPage') is False}


def review_votes(review, profile):
    if review['state'] in ('DISMISSED', 'PENDING'):
        return []
    votes = []
    if review['state'] == 'CHANGES_REQUESTED':
        votes.append('changes_requested')
    if review['state'] == 'APPROVED' and review['authorAssociation'] in ('OWNER', 'MEMBER', 'COLLABORATOR'):
        votes.append('approved')
    listed = (review['author'] or {}).get('login') in profile['reviewers']
    for text in VERDICT_LINE.findall(review['body']):
        vote = VERDICTS.get(text.strip(' \t\r*_`.'), 'UNKNOWN')
        if listed or vote == 'changes_requested':
            votes.append(vote)
    return votes


def review_facts(pull, profile):
    head = pull['headRefOid']
    votes = [vote for review in pull['reviews']['nodes'] if (review['commit'] or {}).get('oid') == head
             for vote in review_votes(review, profile)]
    # Any block on this commit wins, whatever was posted after it.
    status = next((s for s in ('changes_requested', 'UNKNOWN', 'approved') if s in votes), 'pending')
    threads = pull['reviewThreads']
    return {'status': status, 'head_sha': head,
            'unresolved': sum(not thread['isResolved'] for thread in threads['nodes']),
            'complete': not pull['reviews']['pageInfo']['hasNextPage'] and not threads['pageInfo']['hasNextPage']}


def build_facts(pull, profile, now):
    """`now` must be taken before the request, so evidence is never dated too late."""
    mergeable = {'MERGEABLE': 'clean', 'CONFLICTING': 'conflicting'}.get(pull['mergeable'], 'unknown')
    facts = {
        'policy_version': 1, 'now': now, 'max_age_seconds': 900,
        'pr': {'number': pull['number'], 'state': pull['state'].lower(), 'draft': pull['isDraft'],
               'mergeable': mergeable, 'head_sha': pull['headRefOid']},
        'ci': ci_facts(pull['commits']['nodes'][0]['commit'], profile,
                       only_exempt_paths(pull['files'], profile)),
        'review': review_facts(pull, profile),
        'merge_authorization': None,  # only a person can supply this
    }
    for name in ('pr', 'ci', 'review'):
        facts[name]['observed_at'] = now
    return facts


def gh(*args):
    return json.loads(subprocess.run(['gh', *args], check=True, stdout=subprocess.PIPE, text=True, timeout=60).stdout)


def fetch(repository, number):
    owner, name = repository.split('/')
    for attempt in range(3):
        now = int(time.time())
        pull = gh('api', 'graphql', '-f', 'query=' + QUERY, '-f', 'owner=' + owner, '-f', 'name=' + name,
                  '-F', 'number=%d' % number)['data']['repository']['pullRequest']
        if pull['state'] != 'OPEN' or pull['mergeable'] != 'UNKNOWN':
            break
        time.sleep(3)  # GitHub computes mergeability on first request
    return pull, now


def main(argv):
    profile = json.loads(Path(argv[0]).read_text())
    policy = Path(__file__).with_name('delivery_policy.py')
    decide = runpy.run_path(str(policy), init_globals={'data': None})['decide']
    numbers = [int(value) for value in argv[1:]] or [row['number'] for row in gh(
        'pr', 'list', '-R', profile['repository'], '--state', 'open', '--limit', '1000', '--json', 'number')]
    for number in numbers:
        pull, now = fetch(profile['repository'], number)
        facts = build_facts(pull, profile, now)
        print(json.dumps({'number': number, 'decision': decide(facts), 'facts': facts}))


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])

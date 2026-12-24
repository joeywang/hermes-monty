"""Hermes plugin. Only the host can request a fixed GitHub snapshot."""
import json
import os
from pathlib import Path
import re
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / '.venv/bin/python'
MAX_INPUT_BYTES = 128 * 1024
SLOT = threading.BoundedSemaphore(1)
QUERY = """query($owner:String!, $name:String!) {
  repository(owner:$owner, name:$name) {
    pullRequests(first:20, states:OPEN, orderBy:{field:CREATED_AT,direction:DESC}) {
      nodes { number commits(last:1) { nodes { commit { statusCheckRollup { state contexts(first:10) {
          pageInfo { hasNextPage }
          nodes { ... on CheckRun { name conclusion } ... on StatusContext { context state } }
        } } } } } }
    }
  }
}"""


def snapshot(repo):
    owner, name = repo.split('/')
    out = subprocess.run(['gh', 'api', '--hostname', 'github.com', 'graphql',
                          '-f', 'query=' + QUERY, '-f', 'owner=' + owner, '-f', 'name=' + name],
                         check=True, timeout=8, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env={**os.environ, 'GH_PROMPT_DISABLED': '1', 'GH_PAGER': 'cat'})
    obj = json.loads(out.stdout)
    if obj.get('errors'):
        raise ValueError
    rows = []
    for pr in obj['data']['repository']['pullRequests']['nodes']:
        rollup = pr['commits']['nodes'][0]['commit']['statusCheckRollup']
        contexts = rollup['contexts'] if rollup else None
        failed = []
        truncated = False
        if contexts:
            truncated = contexts['pageInfo']['hasNextPage']
            for check in contexts['nodes']:
                if (check.get('conclusion') or check.get('state')) in ('FAILURE', 'ERROR', 'TIMED_OUT'):
                    name = check.get('name') or check.get('context') or 'unknown'
                    truncated = truncated or len(name) > 80
                    failed.append(name[:80])
        rows.append({'number': int(pr['number']), 'ci': rollup['state'] if rollup else 'UNKNOWN',
                     'failed_checks': failed, 'checks_truncated': truncated})
    return rows


def handle(args, **kwargs):
    if not SLOT.acquire(blocking=False):
        return json.dumps({'error': 'busy'})
    try:
        code = args.get('code')
        if not isinstance(code, str) or not 0 < len(code.encode()) <= 8192 or set(args) - {'code', 'repo', 'data'}:
            return json.dumps({'error': 'invalid request'})
        payload = dict(code=code, data=args.get('data'), prs=[])
        encoded = json.dumps(payload, allow_nan=False).encode()
        if len(encoded) > MAX_INPUT_BYTES:
            return json.dumps({'error': 'input too large'})
        if 'repo' in args:
            repo = args['repo']
            if not re.fullmatch(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+', repo) or repo not in os.getenv('MONTY_REPOS', '').split(','):
                return json.dumps({'error': 'repository not allowed'})
            payload['prs'] = snapshot(repo)
            encoded = json.dumps(payload, allow_nan=False).encode()
            if len(encoded) > MAX_INPUT_BYTES:
                return json.dumps({'error': 'input too large'})
        proc = subprocess.run([str(PYTHON), '-I', str(ROOT / 'worker.py')],
                              input=encoded, env={}, cwd='/', timeout=2,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        return json.dumps(json.loads(proc.stdout), allow_nan=False)
    except subprocess.TimeoutExpired:
        return json.dumps({'error': 'timeout'})
    except Exception:
        return json.dumps({'error': 'invalid input, snapshot or worker unavailable'})
    finally:
        SLOT.release()


def register(ctx):
    ctx.register_tool(name='monty_eval', toolset='monty', handler=handle,
                      check_fn=PYTHON.is_file, schema={
        'name': 'monty_eval',
        'description': 'Evaluate restricted Python in Monty. Last expression returns JSON. Inputs: data and prs (newest 20 open GitHub PRs with number, uppercase ci, failed_checks and checks_truncated, only for an allowed repo). No shell, files or external calls.',
        'parameters': {'type': 'object', 'required': ['code'], 'additionalProperties': False,
                       'properties': {'code': {'type': 'string', 'maxLength': 8192},
                                      'data': {'description': 'Optional JSON value'},
                                      'repo': {'type': 'string', 'description': 'Allowed owner/name'}}}})

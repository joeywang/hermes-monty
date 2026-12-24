import json, os, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as d:
    os.environ.pop('MONTY_REPOS', None)
    os.environ['HERMES_HOME'] = d
    home = Path(d)
    (home / 'plugins').mkdir()
    (home / 'plugins/hermes-monty').symlink_to(Path(__file__).resolve().parent)
    (home / 'config.yaml').write_text('plugins:\n  enabled: [hermes-monty]\n')
    from hermes_cli.plugins import discover_plugins
    from tools.registry import registry
    discover_plugins()
    def call(code, **args):
        return json.loads(registry.dispatch('monty_eval', dict(code=code, **args)))
    assert call('[p["id"] for p in data if not p["ok"]]', data=[dict(id=1,ok=True),dict(id=2,ok=False)]) == {'result':[2]}, call('1+1')
    for code in ['import os\nos.getenv("HOME")', 'open("test.py")', 'terminal("pwd")', 'while True: pass', '"a" * 100000000', '"x" * 50000']:
        assert 'error' in call(code), code
    assert 'error' in call('prs', repo='pydantic/monty')
    assert call('1+1') == {'result':2}
    collision = '{1: "numeric", "1": "text"}'
    for code in [collision, '{"nested": [' + collision + ']}', '({1: "value"},)']:
        rejected = call(code)
        assert 'error' in rejected and len(rejected['error']) < 128, rejected
        assert call('{"1": [{"ok": True}]}') == {'result': {'1': [{'ok': True}]}}
    import subprocess
    from unittest.mock import patch
    real_run = subprocess.run
    checks = [{'name':'lint','conclusion':'FAILURE'}, {'context':'legacy','state':'ERROR'},
              {'name':'ok','conclusion':'SUCCESS'}]
    rollup = {'state':'FAILURE','contexts':{'nodes':checks,'pageInfo':{'hasNextPage':True}}}
    pr = {'number':1,'commits':{'nodes':[{'commit':{'statusCheckRollup':rollup}}]}}
    fixture = {'data':{'repository':{'pullRequests':{'nodes':[pr]}}}}
    launches = []
    def run(cmd, **kw):
        launches.append("gh" if cmd[0] == "gh" else len(kw["input"]))
        if cmd[0] == 'gh':
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(fixture).encode())
        return real_run(cmd, **kw)
    with patch.dict(os.environ, {'MONTY_REPOS':'example/demo'}), patch('subprocess.run', run):
        result = call('prs', repo='example/demo')
        assert result == {'result':[{'number':1,'ci':'FAILURE',
                                    'failed_checks':['lint','legacy'],'checks_truncated':True}]}, result
        for options, rows, expected in [({}, [], []), ({'repo': 'example/demo'}, result['result'], ['gh'])]:
            code = 'len(prs)'
            payload = dict(code=code, data='雪', prs=rows)
            limit = 128 * 1024
            data = '雪' + 'x' * (limit - len(json.dumps(payload).encode()))
            launches.clear()
            assert call(code, data=data, **options) == {'result': len(rows)}
            assert launches == expected + [limit], launches
            launches.clear()
            rejected = call(code, data=data + 'x', **options)
            assert rejected == {'error': 'input too large'}, (rejected, launches)
            assert launches == expected, launches
        launches.clear()
        assert call(code, data='x' * limit, repo='example/demo') == {'error': 'input too large'}
        assert not launches, launches
    print('PASS Hermes discovery, filtering, restrictions, recovery, JSON keys and input limits')

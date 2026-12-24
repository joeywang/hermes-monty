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
    print('PASS Hermes discovery, filtering, restrictions, recovery')

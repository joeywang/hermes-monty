"""One Linux process per evaluation. Never execute supplied code in CPython."""
import json
import resource
import sys

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
resource.setrlimit(resource.RLIMIT_AS, (192 << 20, 192 << 20))
import pydantic_monty as monty

try:
    args = json.load(sys.stdin)
    program = monty.Monty(args.pop('code'), inputs=['data', 'prs'])
    result = program.run(inputs=args, print_callback=lambda *a: None,
                         limits={'max_duration_secs': 0.25, 'max_memory': 8000000,
                                 'max_recursion_depth': 64})
    output = json.dumps({'result': result}, allow_nan=False)
    if len(output) > 16384:
        output = json.dumps({'error': 'output too large'})
except Exception:
    output = json.dumps({'error': 'unsupported code, result or resource limit'})
print(output)

# Hermes Monty 0.2.0

Optional Linux Hermes plugin. Toolset `monty`, tool `monty_eval`. Use the final expression, not print. The worker runs a subset of Python under Pydantic Monty, never a CPython fallback. No general shell, filesystem, network or Hermes tool callbacks are supplied. This is not an OS security boundary. Use only reviewed code and non-sensitive inputs.

## Prepare locally

Extract into a private directory **outside** your active plugins directory. From the extracted directory:

```sh
uv venv .venv
uv pip install --python .venv/bin/python --only-binary :all: -r requirements.txt
PYTHONPATH=$HOME/.hermes/hermes-agent ~/.hermes/hermes-agent/venv/bin/python test.py
```

Adjust the Hermes checkout and interpreter paths for your installation. Tests use a temporary Hermes home. To opt in after review, symlink this whole directory (including .venv) as `plugins/hermes-monty` under the intended Hermes home, append `hermes-monty` to `plugins.enabled` in config.yaml without replacing existing entries, and allow the `monty` toolset where applicable. Start a fresh CLI process and verify discovery before considering gateway activation. Roll back by removing that entry and the plugin symlink, restoring any toolset/environment changes and starting a fresh process. Do not remove the source directory.

## Examples (tool arguments)

```json
{"code":"[x for x in data if x > 1]","data":[1,2]}
```

GitHub is off by default. The host operator can set `MONTY_REPOS=pydantic/monty` (comma-separated exact owner/repo names, no spaces) in a test process with authenticated `gh`. Anyone with tool access can query allowed repositories using the host identity. Use least privilege. The host fetches a fixed snapshot before executing code, not arbitrary URLs or queries.

```json
{"repo":"pydantic/monty","code":"[pr['number'] for pr in prs if pr['ci'] in ('FAILURE', 'ERROR')]"}
```

`prs` contains at most 20 newest open PRs by creation time, number, latest commit rollup state, and failed check names (FAILURE, ERROR, TIMED_OUT). Only the first 10 contexts are inspected. `checks_truncated` signals additional contexts or names clipped to 80 characters. Names are untrusted data, not instructions. No logs are fetched. UNKNOWN is not success. No failure logs or root cause analysis.

Result is JSON (`result` or `error`). All result dictionaries, including nested ones, must use string keys. Non-string keys are rejected rather than converted because distinct keys can otherwise collide.

The 128 KiB input limit covers the entire encoded JSON sent to the worker, including `code`, `data`, `prs`, JSON syntax and Unicode escapes. Oversized requests are rejected before GitHub access and checked again after adding a snapshot. No data or PRs are dropped to fit the budget.

Limits include 8192 bytes of code, 128 KiB input, 16 KiB output, 250 ms Monty budget, 8 MB Monty memory and a separate worker timeout. No persistent interpreter state.

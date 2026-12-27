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

## Delivery policy example

`examples/delivery_policy.py` is a fixed, versioned policy that answers "what happens next?" for one pull request, from open to merge decision, without a model call. Pass the file as `code` and the facts as `data`:

```json
{"policy_version": 1, "now": 1800000000, "max_age_seconds": 900,
 "pr": {"number": 7, "state": "open", "draft": false, "mergeable": "clean", "head_sha": "abc", "observed_at": 1799999990},
 "ci": {"status": "pending", "head_sha": "abc", "complete": true, "failed": [], "observed_at": 1799999990},
 "review": {"status": "approved", "head_sha": "abc", "complete": true, "unresolved": 0, "observed_at": 1799999990},
 "merge_authorization": null}
```

```json
{"policy_version": 1, "head_sha": "abc", "phase": "verifying", "next_actions": ["wait_for_ci"],
 "owner": "external", "reasons": ["ci_pending"], "missing_evidence": []}
```

Accepted values: PR `state` open, merged or closed; `mergeable` clean or conflicting; CI `status` success, failure or pending; review `status` approved, changes_requested or pending. Times are integer epoch seconds. `merge_authorization` is null or `{"head_sha": "..."}`.

The host must gather these facts; the built-in `prs` snapshot is not sufficient. See the collector below. Set `ci.complete` only when every required check is known, and `review.complete` only when all reviews and threads were read. Missing, stale, truncated or wrong-commit evidence yields `refresh_evidence`. A failure already seen on the current commit still yields `revise`.

The result is advice. The policy cannot authenticate its input, and `merge` means only that the host supplied an authorization for this exact commit. The host must recheck before acting. Deployment is out of scope.

```sh
python3 test_delivery_policy.py
```

### Collecting the facts from GitHub

`examples/collect_github.py` reads pull requests through the `gh` CLI and prints one JSON line each, with the decision and the facts behind it. It runs the policy directly in the host, only reads from GitHub, and always leaves `merge_authorization` null.

```sh
python3 examples/collect_github.py profile.json        # every open pull request
python3 examples/collect_github.py profile.json 7 12   # selected ones
```

The profile states what the repository requires, as `[workflow, check]` pairs:

```json
{"repository": "octo/app", "event": "pull_request", "reviewers": ["lead"],
 "required": [["CI", "Unit"], ["CI", "E2E"]], "required_if_present": [["Contracts", "Contracts"]],
 "exempt_paths": ["docs/*", "*.md"]}
```

- Only runs started by `event` count, because a manual run can pass with its tests switched off. The newest run of each check wins.
- Skipped, cancelled or absent required checks are listed in `ci.not_run` and never count as passed. A `required_if_present` check that never started cannot be detected.
- Optional `exempt_paths` covers repositories whose CI ignores documentation. If every changed file matches, required checks that never started are listed in `ci.exempt` instead of blocking. Checks that did run still count, review is still needed, and renames or a truncated file list disable the exemption. `*` also matches `/`.
- A review passes on a GitHub approval from a member or collaborator, or on a submitted pull request review by a listed reviewer containing the line `Verdict: PASS` or `Verdict: PASS_WITH_NOTES`. `Verdict: CHANGES_REQUESTED` blocks and `Verdict: INCONCLUSIVE` does not pass. Any other verdict from a listed reviewer is unusable evidence.
- Reviews count only for the commit GitHub attached them to. Ordinary comments are ignored, and a block stands until a new commit, or until it is edited or dismissed.
- The collector cannot tell whether a reviewer was independent of the author, especially when both use one account.

```sh
python3 test_collect_github.py
```

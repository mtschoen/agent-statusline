# agent-statusline - Test Report

`2026-12-06T03:23:59-05:00`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | maintain |
| **Tests** | 107/107 passed on Linux with coverage; 107/107 passed on Linux with CPython 3.9.25 |
| **Git** | `5970c1c` (`ci/aislop-pin-bump-skips-heavy-jobs`, working tree) |
| **Coverage** | 4867/4867 statements (100%), 0 uncovered, 0 exclusion annotations |
| **Lint** | Ruff: 0 findings; aislop: 0 errors, 21 warnings (94/100 over 198 files), 3 existing suppressions; ShellCheck: 0 findings; informational Pyright: 129 existing errors (0 in the classifier test) |
| **Dependencies** | npm audit: 2 existing high-severity findings, tracked in [the cross-spawn advisory](https://gitea.fleet.sticktoitive.net/schoen/agent-statusline/issues/184) |

## Commands

```bash
fail=0
for test in scripts/verify_*.py; do
    python -m coverage run -a "$test" || fail=1
done
python -m coverage report -m --include="statusline_lib/*" --fail-under=100 || fail=1
python -m coverage json --include="statusline_lib/*" -o "$TMPDIR/coverage.json" || fail=1
test "$fail" -eq 0

for test in scripts/verify_*.py; do python3.9 "$test"; done
ruff check --no-cache .
ruff format --check --no-cache .
pyright
shellcheck $(git ls-files '*.sh')
aislop scan . --json
aislop ci . --json
npm audit --json
python -m py_compile statusline.py subagent_statusline.py statusline_client.py statusline_client_support.py statusline_server.py install.py wrap_nudge.py statusline_lib/*.py scripts/verify_ci_classifier.py ci/classify-changed-paths.py
```

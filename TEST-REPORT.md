# agent-statusline - Test Report

`2026-12-08T06:19:58-05:00`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | best-effort for existing advisory findings; hard gates held |
| **Tests** | 109/109 passed on Linux with coverage |
| **Git** | `ebea035` (`fix/issue-203-concurrency-verifier`, working tree) |
| **Coverage** | 4838/4838 statements (100%), 0 uncovered, 0 exclusion annotations |
| **Lint** | Ruff: 0 findings; aislop: 0 errors, 21 warnings (94/100 over 202 files), 3 existing suppressions |
| **Dependencies** | npm audit: 0 findings |

## Commands

```bash
fail=0
for test in scripts/verify_*.py; do
    python -m coverage run -a "$test" || fail=1
done
python -m coverage report -m --include="statusline_lib/*" --fail-under=100 || fail=1
test "$fail" -eq 0

for test in scripts/verify_*.py; do python3.9 "$test" || exit 1; done
python ci/classify-changed-paths.py
ruff check --no-cache .
ruff format --check --no-cache .
pyright
shellcheck $(git ls-files '*.sh')
aislop scan . --json
aislop ci . --json
npm audit
python -m py_compile statusline.py subagent_statusline.py statusline_client.py statusline_client_support.py statusline_server.py install.py wrap_nudge.py statusline_lib/*.py
```

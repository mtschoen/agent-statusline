# agent-statusline - Test Report

`2026-12-08T00:18:37-05:00`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | best-effort for existing advisory findings; hard gates held |
| **Tests** | 107/107 passed on Linux with coverage; 107/107 passed on Linux with CPython 3.9.25 |
| **Git** | `7ed6ed3` (`fix/issue-181-keep-good-beacon`, working tree) |
| **Coverage** | 4838/4838 statements (100%), 0 uncovered, 0 exclusion annotations |
| **Lint** | Ruff: 0 findings; aislop: 0 errors, 21 warnings (94/100 over 199 files), 3 existing suppressions; ShellCheck: 0 findings; informational Pyright: 137 existing errors, 2 warnings (0 on changed lines) |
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

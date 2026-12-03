# agent-statusline - Test Report

`2026-12-03T14:42:51-08:00`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | maintain |
| **Tests** | 106 total (106 passed, 0 failed, 0 skipped) |
| **Git** | `16b53b3` (`feat/agy-qol`, working tree) |
| **Coverage** | 4867/4867 statements (100%), 0 uncovered, 0 exclusion annotations |
| **Lint** | ruff: 0 findings; aislop: 0 errors, 21 warnings (score 94/100 over 196 files); 3 per-case suppressions |
| **Dependencies** | npm audit: 0 vulnerabilities |

## Commands

```bash
python -m coverage erase
fail=0
for test in scripts/verify_*.py; do
    python -m coverage run -a "$test" || fail=1
done
python -m coverage report -m --include="statusline_lib/*" --fail-under=100 || fail=1
exit "$fail"

ruff format --check .
ruff check .
aislop scan .
aislop ci .
npm audit
python -m py_compile statusline.py subagent_statusline.py statusline_client.py statusline_client_support.py statusline_server.py install.py installer.py wrap_nudge.py statusline_lib/*.py
```

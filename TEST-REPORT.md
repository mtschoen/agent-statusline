# agent-statusline - Test Report

`2026-11-16T18:03:26-08:00`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | maintain |
| **Tests** | 102 total (102 passed, 0 failed, 0 skipped) |
| **Git** | `48dbe24` (`pr-crew/direct-issue-28016-91949fc8`, working tree) |
| **Coverage** | 4116/4116 statements (100%), 0 uncovered, 0 exclusion annotations |
| **Lint** | ruff: 0 findings; aislop: 0 errors, 17 pre-existing warnings (score 95/100 over 182 files); 2 per-case suppressions, 0 documented exceptions |
| **Dependencies** | npm audit: 3 moderate dev-only advisories (transitive hono <=4.13.15 under @schoen/aislop) |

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
python -m py_compile statusline.py subagent_statusline.py statusline_client.py statusline_client_support.py statusline_server.py install.py wrap_nudge.py statusline_lib/*.py
```

"""Verify the weekly quota sample never waits on a Fable history write.

Covers:
  - a Fable write held at its I/O boundary does not block the weekly sample
  - both pools keep their own state after the two writes interleave
  - a Fable entry recorded in the shared file (the earlier layout) is still
    read, and carried into the Fable file by the next sample

Each check runs against a temp HOME, so no live ~/.claude data is read.
"""

import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_quota_history import (
    _ENCODING,
    _HOUR,
    _RESETS_AT,
    _effective,
    _expect,
    _isolated_home,
)

import statusline_lib.quota_history as quota_history

# Only reached when the weekly sample is blocked; a passing run never waits.
_HANG_GUARD_SECONDS = 10.0


def _check_held_fable_write_does_not_block_weekly(failures):
    real_write = quota_history.write_ttl_cache
    writing, release = threading.Event(), threading.Event()

    def held_for_fable(path, payload):
        if "fable" in payload["pools"]:
            writing.set()
            release.wait(_HANG_GUARD_SECONDS * 2)
        real_write(path, payload)

    def sample(pool, util):
        before_reset = _RESETS_AT - _HOUR - 600
        quota_history.record_sample(pool, "src", util, _RESETS_AT, before_reset)

    with _isolated_home():
        quota_history.write_ttl_cache = held_for_fable
        fable = threading.Thread(target=sample, args=("fable", 70), daemon=True)
        weekly = threading.Thread(target=sample, args=("seven_day", 40), daemon=True)
        try:
            fable.start()
            _expect(
                failures, "fable write held", writing.wait(_HANG_GUARD_SECONDS), True
            )
            weekly.start()
            weekly.join(_HANG_GUARD_SECONDS)
            _expect(failures, "weekly sample blocked", weekly.is_alive(), False)
        finally:
            release.set()
            fable.join(_HANG_GUARD_SECONDS)
            weekly.join(_HANG_GUARD_SECONDS)
            quota_history.write_ttl_cache = real_write
        for pool in ("fable", "seven_day"):
            after_reset = _RESETS_AT - _HOUR + 600
            quota_history.record_sample(pool, "src", 3, _RESETS_AT, after_reset)
            _expect(failures, f"{pool} state", _effective(pool), _RESETS_AT - _HOUR)


def _check_shared_file_fable_entry_is_carried_over(failures):
    with _isolated_home() as home:
        directory = os.path.join(home, ".claude")
        os.makedirs(directory)
        shared = os.path.join(directory, ".statusline-quota-history.json")
        start = _RESETS_AT - 3 * _HOUR
        entry = {
            "resets_at": int(_RESETS_AT),
            "effective_start_unix": start,
            "high_water": 5,
            "sources": {"dashboard": 5},
            "post_reset_sources": ["dashboard"],
        }
        with open(shared, "w", encoding=_ENCODING) as f:
            json.dump({"pools": {"fable": entry}}, f)
        _expect(failures, "shared entry read", _effective("fable"), start)
        quota_history.record_sample("fable", "dashboard", 6, _RESETS_AT, start + 60)
        os.remove(shared)
        _expect(failures, "carried into own file", _effective("fable"), start)


def check(failures):
    _check_held_fable_write_does_not_block_weekly(failures)
    _check_shared_file_fable_entry_is_carried_over(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: weekly quota sampling is independent of Fable history writes")


if __name__ == "__main__":
    main()

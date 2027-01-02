"""Verify the Fable pace start reported by the quota dashboard (`usage_starts`).

Covers:
  - a reported start is used and the local history is neither read nor fed
  - an empty report means "measure from the window start"
  - no `usage_starts` dict (older dashboard) keeps local reset detection
  - the start is looked up under the matched window's name; without one, a
    single weekly entry is used
  - malformed, late and future values degrade to the window start

Each check builds its own fixtures; the dashboard fetch is faked.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_fable_quota import _TEST_HOST, NOW, RESET_AT_MIDWEEK, _Fixture

import statusline_lib.fable_quota as fable_quota
import statusline_lib.quota_history as quota_history
from statusline_lib.quota_dashboard import DashboardOutcome

_HOUR = 3600.0
_REPORTED = NOW - 40 * _HOUR
_LOCAL = NOW - 2 * _HOUR
_ABSENT = object()


def _row(usage_starts, window_name="seven_day"):
    row = {"provider": "anthropic-sub", "pool": "fable"}
    if usage_starts is not _ABSENT:
        row["usage_starts"] = usage_starts
    if window_name is None:
        row.update(headroom_fraction=0.36, resets_at=RESET_AT_MIDWEEK)
    else:
        row["windows"] = [
            {
                "name": window_name,
                "used_percentage": 64.0,
                "resets_at": RESET_AT_MIDWEEK,
            }
        ]
    return row


def _refresh(row):
    """The cache entry one refresh publishes for this provider row."""
    outcome = DashboardOutcome("ok", {"providers": [row]})
    with patch.object(fable_quota, "fetch_observed_or_providers", return_value=outcome):
        fable_quota.refresh_fable_quota_cache(None)
    return fable_quota.read_raw_cache(fable_quota._quota_cache_path())


def _history_file(home):
    return os.path.join(home, ".claude", ".statusline-quota-history-fable.json")


def _seed_local_reset():
    for util, when in ((90.0, _LOCAL), (64.0, _LOCAL)):
        quota_history.record_sample("fable", "dashboard", util, RESET_AT_MIDWEEK, when)


def _check_start(failures, label, row, expected, seed_local=True):
    """One refresh over an optional local reset; the local file must not move."""
    with _Fixture() as fx:
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        path = _history_file(fx.home)
        before = None
        if seed_local:
            _seed_local_reset()
            with open(path, "rb") as f:
                before = f.read()
        entry = _refresh(row)
        got = entry.get("effective_start_unix")
        if got != expected:
            failures.append(f"{label}: expected start {expected!r}, got {got!r}")
        after = None
        if os.path.exists(path):
            with open(path, "rb") as f:
                after = f.read()
        if after != before:
            failures.append(f"{label}: local Fable history must stay untouched")


def _check_reported_start_wins(failures):
    row = _row({"seven_day": _REPORTED})
    _check_start(failures, "reported over local", row, _REPORTED)
    _check_start(failures, "reported, no local", row, _REPORTED, seed_local=False)
    with _Fixture() as fx:
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        _refresh(row)
        out = fable_quota.format_fable_quota()
        # 64% used 40h after the reset, 84h before the window ends.
        expected = f"{100 * 40 / 64 - 40 - 84:+.1f}h"
        if expected not in out:
            failures.append(f"pace from reported start {expected}: {out!r}")


def _check_empty_report_means_window_start(failures):
    _check_start(failures, "empty report", _row({}), None)
    _check_start(failures, "other window", _row({"five_hour": _REPORTED}), None)


def _check_window_names(failures):
    for name in ("weekly", "weekly_scoped", "7d"):
        _check_start(
            failures, name, _row({name: _REPORTED}, window_name=name), _REPORTED
        )
    mismatched = _row({"weekly": _REPORTED})
    _check_start(failures, "keyed by matched window", mismatched, None)


def _check_row_level_headroom(failures):
    for label, starts, expected in (
        ("one weekly entry", {"7d": _REPORTED, "five_hour": _LOCAL}, _REPORTED),
        ("two weekly entries", {"7d": _REPORTED, "weekly": _LOCAL}, None),
        ("no weekly entry", {"five_hour": _LOCAL}, None),
        ("empty", {}, None),
    ):
        _check_start(failures, label, _row(starts, window_name=None), expected)


def _check_malformed_values(failures):
    for label, value in (
        ("null", None),
        ("text", str(_REPORTED)),
        ("boolean", True),
        ("list", [_REPORTED]),
        ("nan", float("nan")),
        ("negative infinity", float("-inf")),
        ("at reset", RESET_AT_MIDWEEK),
        ("after reset", RESET_AT_MIDWEEK + 1),
        ("future", NOW + 1),
    ):
        _check_start(failures, label, _row({"seven_day": value}), None)
    _check_start(failures, "now", _row({"seven_day": NOW}), NOW)
    no_reset = _row({"five_hour": _REPORTED}, window_name="five_hour")
    _check_start(failures, "no weekly reset time", no_reset, None)


def _check_older_dashboard_keeps_local_detection(failures):
    for label, value in (
        ("absent", _ABSENT),
        ("null", None),
        ("list", [_REPORTED]),
        ("number", _REPORTED),
    ):
        with _Fixture() as fx:
            fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
            _seed_local_reset_with_drop()
            entry = _refresh(_row(value))
            if entry.get("effective_start_unix") != _LOCAL:
                failures.append(f"{label}: local detection expected: {entry!r}")
            stored = quota_history._read_entry("fable")
            if stored.get("sampled_at") != {"dashboard": NOW}:
                failures.append(f"{label}: local history must be fed: {stored!r}")


def _seed_local_reset_with_drop():
    """A local history holding a reset dated exactly `_LOCAL`."""
    for util, when in ((90.0, _LOCAL - _HOUR), (64.0, _LOCAL + _HOUR)):
        quota_history.record_sample("fable", "dashboard", util, RESET_AT_MIDWEEK, when)


def check(failures):
    _check_reported_start_wins(failures)
    _check_empty_report_means_window_start(failures)
    _check_window_names(failures)
    _check_row_level_headroom(failures)
    _check_malformed_values(failures)
    _check_older_dashboard_keeps_local_detection(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Fable pace start from the dashboard's usage_starts")


if __name__ == "__main__":
    main()

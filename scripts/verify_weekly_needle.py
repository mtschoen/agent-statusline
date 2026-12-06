"""Verify _weekly_deltas guards and weekly_needle (verbose + exception) in
statusline_lib/pace.py. The _pace_hourly_cached stale-while-revalidate
contract and the agent-walker pace-hourly call live in verify_pace_refresh.py.

Run from anywhere; imports from `agent-statusline` by path.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.pace as pace

_WIN_START = 1_748_000_000.0
_PERIOD = 7 * 86400
_TEXT_ENCODING = "utf-8"


def _make_rl(util, resets_at):
    return {"seven_day": {"used_percentage": util, "resets_at": resets_at}}


def _pin(now, hourly):
    real_now = pace._now_unix
    real_cached = pace._pace_hourly_cached
    pace._now_unix = lambda: now
    pace._pace_hourly_cached = lambda _ws, _pool=None: hourly
    return real_now, real_cached


def _restore(real_now, real_cached):
    pace._now_unix = real_now
    pace._pace_hourly_cached = real_cached


def _check_weekly_deltas_none_guards(failures):
    """Cover the early-return None guards in _weekly_deltas (lines 254, 259)."""
    if pace._weekly_deltas(None, _WIN_START + _PERIOD, _PERIOD) is not None:
        failures.append("util=None should return None")
    if pace._weekly_deltas(0, _WIN_START + _PERIOD, _PERIOD) is not None:
        failures.append("util=0 should return None")
    if pace._weekly_deltas(50, 0, _PERIOD) is not None:
        failures.append("resets_at=0 should return None")

    resets_at = _WIN_START + _PERIOD
    real_now = pace._now_unix
    real_cached = pace._pace_hourly_cached
    pace._now_unix = lambda: _WIN_START - 3600
    pace._pace_hourly_cached = lambda _ws, _pool=None: [1.0] * 10
    try:
        if pace._weekly_deltas(50, resets_at, _PERIOD) is not None:
            failures.append("elapsed<=0 should return None")
    finally:
        pace._now_unix = real_now
        pace._pace_hourly_cached = real_cached

    real_now = pace._now_unix
    real_cached = pace._pace_hourly_cached
    pace._now_unix = lambda: _WIN_START + _PERIOD + 3600
    pace._pace_hourly_cached = lambda _ws, _pool=None: [1.0] * 10
    try:
        if pace._weekly_deltas(50, resets_at, _PERIOD) is not None:
            failures.append("remaining<=0 should return None")
    finally:
        pace._now_unix = real_now
        pace._pace_hourly_cached = real_cached


def _check_weekly_deltas_cumulative_none(failures):
    """Cover the cumulative_delta is None propagation (line 267).

    With the guards at lines 253-259 already passed, the real project_delta
    cannot return a None cumulative (its degenerate-input conditions are the
    same ones _weekly_deltas pre-checks), so exercise the documented (None,
    None) contract by assignment on the module-level imported name.
    """
    resets_at = _WIN_START + _PERIOD
    real_now = pace._now_unix
    real_cached = pace._pace_hourly_cached
    real_project_delta = pace.project_delta
    pace._now_unix = lambda: _WIN_START + 84 * 3600
    pace._pace_hourly_cached = lambda _ws, _pool=None: [1.0] * 84
    pace.project_delta = lambda *arguments, **keywords: (None, None)
    try:
        if pace._weekly_deltas(50, resets_at, _PERIOD) is not None:
            failures.append("project_delta returning None should return None")
    finally:
        pace._now_unix = real_now
        pace._pace_hourly_cached = real_cached
        pace.project_delta = real_project_delta


def _check_weekly_needle_deltas_none(failures):
    """Cover the deltas is None -> return '' branch (line 284). util=0 makes
    _weekly_deltas bail deterministically at its first guard."""
    result = pace.weekly_needle(_make_rl(0, _WIN_START + _PERIOD))
    if result != "":
        failures.append(
            f"weekly_needle with no deltas should return '', got {result!r}"
        )


def _check_weekly_needle_verbose(failures):
    """Cover the verbose path (lines 288-291)."""
    resets_at = _WIN_START + _PERIOD
    now = _WIN_START + 84 * 3600
    hourly = [1.0] * 84

    real_now, real_cached = _pin(now, hourly)
    import statusline_lib.prefs as _prefs

    real_prefs_path = _prefs.prefs_path
    prefs_file = None
    try:
        import tempfile as _tf

        with _tf.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, encoding=_TEXT_ENCODING
        ) as pf:
            json.dump({"STATUSLINE_VERBOSE_PACE": "1"}, pf)
            prefs_file = pf.name

        _prefs.prefs_path = lambda: prefs_file
        result = pace.weekly_needle(_make_rl(50, resets_at))
    finally:
        _restore(real_now, real_cached)
        _prefs.prefs_path = real_prefs_path
        if prefs_file is not None:
            try:
                os.unlink(prefs_file)
            except OSError as exc:
                failures.append(f"could not clean up prefs file: {exc}")

    if "/" not in result:
        failures.append(f"verbose weekly_needle should contain '/', got {result!r}")


def _check_weekly_needle_exception_path(failures):
    """Cover the except Exception: return '' path (lines 300-301)."""

    class _Broken:
        def get(self, key, default=None):
            raise RuntimeError("injected")

    result = pace.weekly_needle(_Broken())
    if result != "":
        failures.append(f"weekly_needle exception should return '', got {result!r}")


def check(failures):
    _check_weekly_deltas_none_guards(failures)
    _check_weekly_deltas_cumulative_none(failures)
    _check_weekly_needle_deltas_none(failures)
    _check_weekly_needle_verbose(failures)
    _check_weekly_needle_exception_path(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: _weekly_deltas guards; weekly_needle verbose/exception")


if __name__ == "__main__":
    main()

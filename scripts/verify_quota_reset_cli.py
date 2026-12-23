"""Verify `statusline_ctl.py quota-reset` sets and clears a pool's reset time.

Covers:
  - set and clear for both pools, in unix seconds and ISO 8601
  - a set reset behaves like a detected one: a changed sample becomes eligible
    for reset-aware pace and a catch-up does not move the reset
  - refusals (no current window, outside the window, future, malformed) leave
    the stored state alone

Each check runs against a temp HOME, so no live ~/.claude data is read.
"""

import contextlib
import io
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_quota_history import _HOUR, _WEEK, _effective, _expect, _isolated_home

import statusline_ctl
import statusline_lib.quota_history as quota_history

_NOW = 1_800_000_000.0
_RESETS_AT = _NOW + 50 * _HOUR
_WINDOW_START = _RESETS_AT - _WEEK


@contextlib.contextmanager
def _clock():
    real = time.time
    time.time = lambda: _NOW
    try:
        with _isolated_home():
            yield
    finally:
        time.time = real


def _run(*args):
    """(exit code, stdout plus stderr) of one quota-reset command."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        code = statusline_ctl.main(["quota-reset", *args])
    return code, output.getvalue()


def _seed(pool):
    quota_history.record_sample(pool, "idle", 80, _RESETS_AT, _NOW - _HOUR)


def _check_set_and_clear(failures):
    start = _NOW - 20 * _HOUR
    iso = datetime.fromtimestamp(start, timezone.utc).isoformat()
    for name, pool in (("weekly", "seven_day"), ("fable", "fable")):
        for text in (str(start), iso, iso.replace("+00:00", "Z")):
            with _clock():
                _seed(pool)
                code, output = _run("set", name, text)
                _expect(failures, f"{name} set {text}", code, 0)
                _expect(
                    failures, "set output", f"{name}: reset time set" in output, True
                )
                _expect(failures, "stored", _effective(pool, _RESETS_AT), start)
                code, output = _run("clear", name)
                _expect(failures, f"{name} clear", code, 0)
                _expect(failures, "clear output", "cleared" in output, True)
                _expect(
                    failures, "cleared", _effective(pool, _RESETS_AT), _WINDOW_START
                )


def _check_set_reset_acts_like_a_detected_one(failures):
    start = _NOW - 20 * _HOUR
    with _clock():
        _seed("seven_day")
        _run("set", "weekly", str(start))
        source_start = quota_history.effective_window_start
        arguments = ("seven_day", _RESETS_AT, _WEEK, "idle")
        _expect(failures, "unchanged source withheld", source_start(*arguments), None)
        returned = quota_history.record_sample("seven_day", "idle", 5, _RESETS_AT, _NOW)
        _expect(failures, "catch-up keeps the reset", returned, start)
        _expect(failures, "changed source eligible", source_start(*arguments), start)


def _check_refusals(failures):
    with _clock():
        code, output = _run("set", "weekly", str(_NOW - _HOUR))
        _expect(
            failures, "no history", (code, "no current window" in output), (1, True)
        )
        quota_history.record_sample(
            "seven_day", "a", 40, _NOW - _HOUR, _NOW - 2 * _HOUR
        )
        _expect(failures, "expired window", _run("clear", "weekly")[0], 1)
        _seed("seven_day")
        _run("set", "weekly", str(_NOW - 3 * _HOUR))
        for text in (str(_WINDOW_START - 1), str(_NOW + 1)):
            code, output = _run("set", "weekly", text)
            _expect(failures, f"outside {text}", (code, "window" in output), (1, True))
        for args in (
            (),
            ("set", "weekly"),
            ("set", "monthly", "1"),
            ("set", "weekly", "yesterday"),
            ("set", "weekly", "2027-01-15T00:00:00"),
            ("clear",),
        ):
            code, output = _run(*args)
            _expect(failures, f"usage {args}", (code, "usage" in output), (2, True))
        _expect(
            failures,
            "state untouched",
            _effective("seven_day", _RESETS_AT),
            _NOW - 3 * _HOUR,
        )


def check(failures):
    _check_set_and_clear(failures)
    _check_set_reset_acts_like_a_detected_one(failures)
    _check_refusals(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: quota-reset sets and clears a pool's reset time")


if __name__ == "__main__":
    main()

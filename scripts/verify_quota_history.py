"""Verify quota_history reset detection and the reset-aware pace math.

Covers:
  - record_sample: per-source reset detection, idle-session safety, the
    high-water guard, new-window replacement, resets_at jitter, bounded sources
  - state file: absent, torn, wrong shape, write failure
  - effective_window_start / post_reset_hourly
  - pace: weekly wk number, current-rate calibration and weekly_sustainable_rate
    measure only post-reset spend; no recorded reset leaves the math unchanged
  - record_weekly_rate_limits: skips missing or non-numeric fields

Each check runs against a temp HOME, so no live ~/.claude data is read.
"""

import contextlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.pace as pace
import statusline_lib.quota_history as quota_history

_ENCODING = "utf-8"
_HOUR = 3600.0
_WEEK = 7 * 86400
_RESETS_AT = 1_800_000_000.0
_OLD_TEXT = f"{100 * 114.5 / 40 - 168:+.1f}h"
_PATCHED_ENV = ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR", "STATUSLINE_PLATFORM")


@contextlib.contextmanager
def _isolated_home():
    saved = {key: os.environ.get(key) for key in _PATCHED_ENV}
    with tempfile.TemporaryDirectory(prefix="quota-history-test-") as home:
        os.environ["HOME"] = home
        os.environ["USERPROFILE"] = home
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("STATUSLINE_PLATFORM", None)
        try:
            yield home
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


@contextlib.contextmanager
def _pinned(now, hourly):
    real_now, real_cached = pace._now_unix, pace._pace_hourly_cached
    pace._now_unix = lambda: now
    pace._pace_hourly_cached = lambda _start, _pool=None: hourly
    try:
        yield
    finally:
        pace._now_unix, pace._pace_hourly_cached = real_now, real_cached


def _effective(pool="seven_day", resets_at=_RESETS_AT):
    return quota_history.effective_window_start(pool, resets_at, _WEEK)


def _expect(failures, label, actual, expected):
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


def _check_no_history_is_window_start(failures):
    with _isolated_home():
        _expect(failures, "absent file", _effective(), _RESETS_AT - _WEEK)


def _check_same_session_drop_detected(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "a", 40, _RESETS_AT, 1000.0)
        record("seven_day", "a", 41, _RESETS_AT, _RESETS_AT - 3 * _HOUR - 600)
        _expect(failures, "rise is not a reset", _effective(), _RESETS_AT - _WEEK)
        record("seven_day", "a", 3, _RESETS_AT, _RESETS_AT - 3 * _HOUR + 600)
        _expect(failures, "drop detected", _effective(), _RESETS_AT - 3 * _HOUR)


def _check_low_other_session_does_not_hide_first_reset(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "idle", 0, _RESETS_AT, 1000.0)
        reset_time = _RESETS_AT - 77.5 * _HOUR
        record("seven_day", "active", 80, _RESETS_AT, reset_time - 600)
        record("seven_day", "active", 3, _RESETS_AT, reset_time + 600)
        _expect(failures, "own drop before first reset", _effective(), reset_time)


def _check_small_drop_is_not_a_reset(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "a", 40, _RESETS_AT, 1000.0)
        record("seven_day", "a", 39, _RESETS_AT, _RESETS_AT - 3 * _HOUR)
        _expect(failures, "one point down", _effective(), _RESETS_AT - _WEEK)


def _check_idle_session_is_ignored(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "active", 31, _RESETS_AT, 1000.0)
        record("seven_day", "idle", 20, _RESETS_AT, 1010.0)
        for tick in range(5):
            record("seven_day", "idle", 20, _RESETS_AT, 1100.0 + tick)
            record("seven_day", "active", 32 + tick, _RESETS_AT, 1200.0 + tick)
        _expect(failures, "stale lower value", _effective(), _RESETS_AT - _WEEK)


def _check_later_sessions_do_not_move_reset(failures):
    with _isolated_home():
        record = quota_history.record_sample
        first_reset = _RESETS_AT - 5 * _HOUR
        record("seven_day", "a", 40, _RESETS_AT, first_reset - 600)
        record("seven_day", "b", 40, _RESETS_AT, first_reset - 600)
        record("seven_day", "a", 3, _RESETS_AT, first_reset + 600)
        _expect(failures, "first reset", _effective(), first_reset)
        record("seven_day", "b", 25, _RESETS_AT, first_reset + 600)
        _expect(failures, "idle session waking", _effective(), first_reset)
        second_reset = first_reset + 2 * _HOUR
        record("seven_day", "b", 1, _RESETS_AT, 2 * second_reset - first_reset - 600)
        _expect(failures, "genuine second drop", _effective(), second_reset)


def _check_new_window_clears_start(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "a", 40, _RESETS_AT, 1000.0)
        record("seven_day", "a", 3, _RESETS_AT, _RESETS_AT - _HOUR)
        next_window = _RESETS_AT + _WEEK
        record("seven_day", "a", 2, next_window, _RESETS_AT + 60)
        _expect(failures, "new window", _effective(resets_at=next_window), _RESETS_AT)
        _expect(failures, "old window", _effective(), _RESETS_AT - _WEEK)


def _check_resets_at_jitter(failures):
    with _isolated_home():
        record = quota_history.record_sample
        early, late = _RESETS_AT - _HOUR - 600, _RESETS_AT - _HOUR + 600
        record("fable", "dashboard", 40, _RESETS_AT + 0.827, early)
        record("fable", "dashboard", 3, _RESETS_AT + 0.015, late)
        _expect(
            failures,
            "jitter keeps one window",
            _effective("fable", _RESETS_AT + 0.4),
            _RESETS_AT - _HOUR,
        )


def _check_effective_start_must_lie_in_window(failures):
    with _isolated_home() as home:
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        os.makedirs(os.path.dirname(path))
        for start in (_RESETS_AT - 2 * _WEEK, _RESETS_AT + 5, "soon"):
            entry = {
                "resets_at": int(_RESETS_AT),
                "effective_start_unix": start,
                "high_water": 40,
                "sources": {},
            }
            with open(path, "w", encoding=_ENCODING) as f:
                json.dump({"pools": {"seven_day": entry}}, f)
            _expect(failures, f"start {start!r}", _effective(), _RESETS_AT - _WEEK)


def _check_unchanged_sample_does_not_write(failures):
    with _isolated_home() as home:
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, 1000.0)
        os.remove(path)
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, 2000.0)
        # The file was removed, so the second call sees a new window and writes;
        # call once more with the file present to prove an unchanged sample is silent.
        before = os.stat(path).st_mtime_ns
        os.utime(path, ns=(before - 10**9, before - 10**9))
        pinned = os.stat(path).st_mtime_ns
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, 2030.0)
        _expect(failures, "unchanged sample", os.stat(path).st_mtime_ns, pinned)


def _check_sources_are_bounded(failures):
    with _isolated_home() as home:
        for index in range(quota_history._MAX_SOURCES + 10):
            quota_history.record_sample(
                "seven_day", f"s{index}", 10 + index % 5, _RESETS_AT, 1000.0
            )
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        with open(path, encoding=_ENCODING) as f:
            sources = json.load(f)["pools"]["seven_day"]["sources"]
        _expect(failures, "source count", len(sources), quota_history._MAX_SOURCES)
        if "s0" in sources or f"s{quota_history._MAX_SOURCES + 9}" not in sources:
            failures.append("oldest source should be dropped, newest kept")


def _check_corrupt_and_wrong_shape_state(failures):
    with _isolated_home() as home:
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        os.makedirs(os.path.dirname(path))
        for body in ("{torn", "[]", '{"pools": 3}', '{"pools": {"seven_day": 7}}'):
            with open(path, "w", encoding=_ENCODING) as f:
                f.write(body)
            _expect(failures, f"read {body}", _effective(), _RESETS_AT - _WEEK)
            quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, 1000.0)
            with open(path, encoding=_ENCODING) as f:
                stored = json.load(f)["pools"]["seven_day"]
            _expect(failures, f"rewritten {body}", stored["high_water"], 40)


def _check_write_failure_is_swallowed(failures):
    with _isolated_home() as home:
        with open(os.path.join(home, ".claude"), "w", encoding=_ENCODING) as f:
            f.write("a file where the directory should be")
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, 1000.0)
        _expect(failures, "unwritable", _effective(), _RESETS_AT - _WEEK)


def _check_post_reset_slice(failures):
    hourly = list(range(168))
    window_start = _RESETS_AT - _WEEK
    _expect(
        failures,
        "post-reset slice",
        quota_history.post_reset_hourly(
            hourly, window_start, window_start + 144 * _HOUR + 5
        ),
        hourly[145:],
    )
    _expect(
        failures,
        "aligned reset keeps boundary bucket",
        quota_history.post_reset_hourly(
            hourly, window_start, window_start + 144 * _HOUR
        ),
        hourly[144:],
    )


def _check_record_weekly_rate_limits(failures):
    with _isolated_home() as home:
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        good = {"used_percentage": 40, "resets_at": _RESETS_AT}
        skipped = (
            (None, "s"),
            ({"seven_day": "bad"}, "s"),
            ({"seven_day": good}, ""),
            ({"seven_day": {"used_percentage": "40", "resets_at": _RESETS_AT}}, "s"),
            ({"seven_day": {"used_percentage": 40, "resets_at": None}}, "s"),
            ({"seven_day": {"used_percentage": True, "resets_at": _RESETS_AT}}, "s"),
        )
        for rate_limits, session in skipped:
            quota_history.record_weekly_rate_limits(rate_limits, session, 1000.0)
        _expect(failures, "nothing recorded", os.path.exists(path), False)
        quota_history.record_weekly_rate_limits({"seven_day": good}, "s", 1000.0)
        with open(path, encoding=_ENCODING) as f:
            sources = json.load(f)["pools"]["seven_day"]["sources"]
        _expect(failures, "recorded", sources, {"s": 40})


def _seed_reset(pool, hours_ago_reset):
    reset_time = _RESETS_AT - _WEEK + (168 - 53.5 - hours_ago_reset) * _HOUR
    quota_history.record_sample(pool, "src", 70, _RESETS_AT, reset_time - 600)
    quota_history.record_sample(pool, "src", 5, _RESETS_AT, reset_time + 600)


def _check_weekly_pace_and_calibration_use_post_reset_buckets(failures):
    now = _RESETS_AT - 53.5 * _HOUR
    # 114 hourly buckets of pre-reset spend, then 24 post-reset buckets.
    pre, post = [10.0] * 90, [1.0] * 24
    with _isolated_home(), _pinned(now, pre + post):
        baseline = pace._weekly_deltas(40, _RESETS_AT, _WEEK)
        _seed_reset("seven_day", 24)
        fixed = pace._weekly_deltas(40, _RESETS_AT, _WEEK, source="src")
        rate = pace.weekly_sustainable_rate(
            {
                "seven_day": {
                    "used_percentage": 40,
                    "resets_at": _RESETS_AT,
                    "source": "src",
                }
            }
        )
    if baseline is None or fixed is None or fixed[1] is None or rate is None:
        failures.append(f"unexpected None: {(baseline, fixed, rate)!r}")
        return
    _expect(failures, "baseline cumulative", round(baseline[0] / _HOUR, 2), 118.25)
    _expect(failures, "post-reset cumulative", round(fixed[0] / _HOUR, 1), -17.5)
    _expect(failures, "warmup elapsed is effective", fixed[3], 24 * _HOUR)
    # Calibration: 40% over 23 $ in whole post-reset buckets, current rate 1 $/h.
    pct_per_hour = 1.0 * (40 / 23.0)
    expected_current = (60 / pct_per_hour) * _HOUR - 53.5 * _HOUR
    _expect(
        failures, "post-reset current rate", round(fixed[1]), round(expected_current)
    )
    quota_dollars = 23.0 / 0.40
    expected_rate = (quota_dollars - 23.0) / (53.5 * 60)
    _expect(failures, "sustainable rate", round(rate, 6), round(expected_rate, 6))


def _check_idle_source_withholds_reset_until_wake_up(failures):
    now = _RESETS_AT - 53.5 * _HOUR
    hourly = [1.0] * 114
    with _isolated_home(), _pinned(now, hourly):
        quota_history.record_sample("seven_day", "idle", 92, _RESETS_AT, 1000.0)
        _seed_reset("seven_day", 24)

        def rate_limits(util, source):
            return {
                "seven_day": {
                    "used_percentage": util,
                    "resets_at": _RESETS_AT,
                    "source": source,
                }
            }

        idle_limits = rate_limits(92, "idle")
        idle = pace.format_quota(idle_limits)
        idle_needle = pace.weekly_needle(idle_limits)
        idle_exhaustion = pace.weekly_exhaustion(idle_limits)
        idle_rate = pace.weekly_sustainable_rate(idle_limits)
        quota_history.record_sample("seven_day", "new", 40, _RESETS_AT, now)
        unseen = pace.format_quota(rate_limits(40, "new"))
        active = pace.format_quota(rate_limits(40, "src"))
        quota_history.record_sample("seven_day", "idle", 40, _RESETS_AT, now)
        awake = pace.format_quota(rate_limits(40, "idle"))
        awake_rate = pace.weekly_sustainable_rate(rate_limits(40, "idle"))
        start_after_catch_up = _effective()
    _expect(
        failures,
        "idle shows only raw utilization",
        idle,
        pace.format_quota(idle_limits, show_pace=False),
    )
    _expect(
        failures,
        "unseen source shows only raw utilization",
        unseen,
        pace.format_quota(rate_limits(40, "new"), show_pace=False),
    )
    _expect(failures, "idle needle withheld", idle_needle, "")
    _expect(failures, "idle exhaustion withheld", idle_exhaustion, "")
    _expect(failures, "active uses reset", "-17.5h" in active, True)
    _expect(failures, "idle calibration withheld", idle_rate, None)
    _expect(failures, "wake-up uses reset", "-17.5h" in awake, True)
    got_awake = None if awake_rate is None else round(awake_rate, 6)
    _expect(failures, "wake-up recalibrates", got_awake, 0.010748)
    _expect(
        failures,
        "catch-up is not another reset",
        start_after_catch_up,
        now - 24 * _HOUR,
    )


def _check_partial_reset_hour_does_not_calibrate(failures):
    now = _RESETS_AT - 53.5 * _HOUR
    window_start = _RESETS_AT - _WEEK
    hourly = [0.0] * 168
    hourly[100] = 100.0
    with _isolated_home(), _pinned(now, hourly):
        for util, offset in ((70, -600), (3, 600)):
            quota_history.record_sample(
                "seven_day",
                "src",
                util,
                _RESETS_AT,
                window_start + 100.5 * _HOUR + offset,
            )
        rate = pace.weekly_sustainable_rate(
            {
                "seven_day": {
                    "used_percentage": 41,
                    "resets_at": _RESETS_AT,
                    "source": "src",
                }
            }
        )
    _expect(failures, "partial pre-reset bucket excluded", rate, None)


def _check_no_recorded_reset_leaves_math_unchanged(failures):
    now = _RESETS_AT - 53.5 * _HOUR
    hourly = [2.0] * 114
    with _isolated_home(), _pinned(now, hourly):
        deltas = pace._weekly_deltas(40, _RESETS_AT, _WEEK)
        wk = pace._project_pace(40, _RESETS_AT, _WEEK, True)
        fable = pace._project_pace(40, _RESETS_AT, _WEEK)
    elapsed = 114.5 * _HOUR
    got_cum = None if deltas is None else round(deltas[0])
    _expect(failures, "cumulative", got_cum, round(100 * elapsed / 40 - _WEEK))
    _expect(failures, "wk text", _OLD_TEXT in wk, True)
    _expect(failures, "fable text", _OLD_TEXT in fable, True)


def check(failures):
    _check_no_history_is_window_start(failures)
    _check_same_session_drop_detected(failures)
    _check_low_other_session_does_not_hide_first_reset(failures)
    _check_small_drop_is_not_a_reset(failures)
    _check_idle_session_is_ignored(failures)
    _check_later_sessions_do_not_move_reset(failures)
    _check_new_window_clears_start(failures)
    _check_resets_at_jitter(failures)
    _check_effective_start_must_lie_in_window(failures)
    _check_unchanged_sample_does_not_write(failures)
    _check_sources_are_bounded(failures)
    _check_corrupt_and_wrong_shape_state(failures)
    _check_write_failure_is_swallowed(failures)
    _check_post_reset_slice(failures)
    _check_record_weekly_rate_limits(failures)
    _check_weekly_pace_and_calibration_use_post_reset_buckets(failures)
    _check_idle_source_withholds_reset_until_wake_up(failures)
    _check_partial_reset_hour_does_not_calibrate(failures)
    _check_no_recorded_reset_leaves_math_unchanged(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: quota history reset detection and reset-aware pace math")


if __name__ == "__main__":
    main()

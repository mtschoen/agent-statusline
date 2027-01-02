"""Verify how quota_history dates a reset seen after a sampling gap.

Covers:
  - a detected reset is stamped midway between the source's two samples
  - no usable previous sample time stamps the detecting sample's time
  - an unchanged sample advances the source's sample time at a coarse interval
    and does not write on every call
  - sample times are evicted together with their sources

Each check runs against a temp HOME, so no live ~/.claude data is read.
"""

from __future__ import annotations

import json
import os
import sys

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
from verify_quota_history_rollover import _count_writes

import statusline_lib.quota_history as quota_history

_BEFORE_GAP = _RESETS_AT - 100 * _HOUR
_AFTER_GAP = _RESETS_AT - 20 * _HOUR
_MIDPOINT = _RESETS_AT - 60 * _HOUR


def _history_file(home):
    return os.path.join(home, ".claude", ".statusline-quota-history.json")


def _stored(home):
    with open(_history_file(home), encoding=_ENCODING) as f:
        return json.load(f)["pools"]["seven_day"]


def _sample_time(home, source="a"):
    times = _stored(home).get("sampled_at")
    return times.get(source) if isinstance(times, dict) else None


def _write_stored(home, **overrides):
    entry = {
        "resets_at": int(_RESETS_AT),
        "effective_start_unix": None,
        "high_water": 80,
        "sources": {"a": 80},
        **overrides,
    }
    os.makedirs(os.path.dirname(_history_file(home)), exist_ok=True)
    with open(_history_file(home), "w", encoding=_ENCODING) as f:
        json.dump({"pools": {"seven_day": entry}}, f)


def _sample(util, now_unix, source="a"):
    return quota_history.record_sample("seven_day", source, util, _RESETS_AT, now_unix)


def _check_long_gap_stamps_the_midpoint(failures):
    with _isolated_home():
        _sample(80, _BEFORE_GAP)
        _expect(failures, "returned midpoint", _sample(3, _AFTER_GAP), _MIDPOINT)
        _expect(failures, "stored midpoint", _effective(), _MIDPOINT)


def _check_gap_is_measured_from_the_same_source(failures):
    with _isolated_home():
        _sample(80, _BEFORE_GAP)
        _sample(80, _AFTER_GAP - _HOUR, source="b")
        _sample(3, _AFTER_GAP)
        _expect(failures, "own previous sample", _effective(), _MIDPOINT)


def _check_unusable_previous_time_stamps_now(failures):
    cases = (
        ("no sample times", {}),
        ("wrong shape", {"sampled_at": 7}),
        ("source missing", {"sampled_at": {"b": _BEFORE_GAP}}),
        ("not a number", {"sampled_at": {"a": "soon"}}),
        ("same instant", {"sampled_at": {"a": _AFTER_GAP}}),
        ("later than now", {"sampled_at": {"a": _AFTER_GAP + _HOUR}}),
    )
    for label, overrides in cases:
        with _isolated_home() as home:
            _write_stored(home, **overrides)
            _expect(failures, label, _sample(3, _AFTER_GAP), _AFTER_GAP)
            _expect(
                failures,
                f"{label}: time recorded",
                _sample_time(home),
                _AFTER_GAP,
            )


def _check_unchanged_sample_writes_at_a_coarse_interval(failures):
    with _isolated_home() as home:
        _sample(80, _BEFORE_GAP)
        counter, restore = _count_writes()
        try:
            for second in range(1, 60):
                _sample(80, _BEFORE_GAP + second)
            _expect(failures, "writes inside interval", counter["writes"], 0)
            for second in range(60, 180):
                _sample(80, _BEFORE_GAP + second)
            _expect(failures, "writes over two intervals", counter["writes"], 2)
        finally:
            restore()
        _expect(
            failures,
            "advanced sample time",
            _sample_time(home),
            _BEFORE_GAP + 120,
        )


def _check_idle_repeats_narrow_the_gap(failures):
    with _isolated_home():
        _sample(80, _BEFORE_GAP)
        _sample(80, _AFTER_GAP - 2 * _HOUR)
        _sample(3, _AFTER_GAP)
        _expect(failures, "narrowed gap", _effective(), _AFTER_GAP - _HOUR)


def _check_missing_time_is_recorded_once(failures):
    with _isolated_home() as home:
        _write_stored(home)
        counter, restore = _count_writes()
        try:
            _sample(80, _BEFORE_GAP)
            _sample(80, _BEFORE_GAP + 1)
        finally:
            restore()
        _expect(failures, "one write to record the time", counter["writes"], 1)
        _expect(failures, "time", _stored(home).get("sampled_at"), {"a": _BEFORE_GAP})


def _check_sample_times_are_evicted_with_sources(failures):
    with _isolated_home() as home:
        for index in range(quota_history._MAX_SOURCES + 10):
            _sample(10, _BEFORE_GAP + index, source=f"s{index}")
        entry = _stored(home)
        _expect(
            failures,
            "times match sources",
            sorted(entry.get("sampled_at", {})),
            sorted(entry["sources"]),
        )


def check(failures):
    _check_long_gap_stamps_the_midpoint(failures)
    _check_gap_is_measured_from_the_same_source(failures)
    _check_unusable_previous_time_stamps_now(failures)
    _check_unchanged_sample_writes_at_a_coarse_interval(failures)
    _check_idle_repeats_narrow_the_gap(failures)
    _check_missing_time_is_recorded_once(failures)
    _check_sample_times_are_evicted_with_sources(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: quota history dates a reset inside the sampling gap")


if __name__ == "__main__":
    main()

"""Verify quota_history window rollover, first sightings and render recording.

Covers:
  - a sample for an earlier or already-past window is ignored (no state change,
    no write), so an idle session cannot make the pool entry flap
  - a later reset time replaces the entry and clears the effective start
  - a source's first sighting never raises the high-water mark
  - render_claude_statusline records the session's weekly sample

Each check runs against a temp HOME, so no live ~/.claude data is read.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_quota_history import (
    _ENCODING,
    _HOUR,
    _RESETS_AT,
    _WEEK,
    _effective,
    _expect,
    _isolated_home,
)

import statusline_lib.quota_history as quota_history


def _count_writes():
    """Patch the module's writer with a counting wrapper; returns (counter, restore)."""
    real = quota_history.write_ttl_cache
    counter = {"writes": 0}

    def counting(path, payload):
        counter["writes"] += 1
        real(path, payload)

    quota_history.write_ttl_cache = counting
    return counter, lambda: setattr(quota_history, "write_ttl_cache", real)


def _check_stale_window_is_ignored(failures):
    with _isolated_home() as home:
        record = quota_history.record_sample
        current, stale = _RESETS_AT + _WEEK, _RESETS_AT + _WEEK - 86400
        now = _RESETS_AT + 2 * _HOUR
        record("seven_day", "active", 40, current, now)
        record("seven_day", "active", 3, current, now + 60)
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        with open(path, encoding=_ENCODING) as f:
            before = json.load(f)["pools"]
        counter, restore = _count_writes()
        try:
            for tick in range(4):
                record("seven_day", "idle", 90, stale, now + 100 + tick)
                record("seven_day", "active", 3, current, now + 100 + tick)
        finally:
            restore()
        with open(path, encoding=_ENCODING) as f:
            after = json.load(f)["pools"]
        _expect(failures, "stale sample leaves entry", after, before)
        _expect(failures, "no writes", counter["writes"], 0)
        _expect(failures, "start survives", _effective(resets_at=current), now + 30)


def _check_past_resets_at_creates_nothing(failures):
    with _isolated_home() as home:
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, _RESETS_AT)
        quota_history.record_sample("seven_day", "a", 40, _RESETS_AT, _RESETS_AT + 5)
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        _expect(failures, "nothing written", os.path.exists(path), False)


def _check_later_window_replaces_entry(failures):
    with _isolated_home():
        record = quota_history.record_sample
        record("seven_day", "a", 40, _RESETS_AT, 1000.0)
        record("seven_day", "a", 3, _RESETS_AT, _RESETS_AT - _HOUR)
        record("seven_day", "a", 2, _RESETS_AT + _WEEK, _RESETS_AT + 60)
        _expect(failures, "old start cleared", _effective(), _RESETS_AT - _WEEK)
        later = _effective(resets_at=_RESETS_AT + _WEEK)
        _expect(failures, "fresh window", later, _RESETS_AT)


def _check_first_sighting_does_not_raise_high_water(failures):
    with _isolated_home() as home:
        record = quota_history.record_sample
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        first_reset = _RESETS_AT - 5 * _HOUR
        record("seven_day", "a", 40, _RESETS_AT, first_reset - 600)
        record("seven_day", "a", 3, _RESETS_AT, first_reset + 600)
        record("seven_day", "a", 20, _RESETS_AT, first_reset + 600)
        record("seven_day", "b", 90, _RESETS_AT, first_reset + 700)
        with open(path, encoding=_ENCODING) as f:
            stored = json.load(f)["pools"]["seven_day"]
        _expect(failures, "high water after first sighting", stored["high_water"], 20)
        _expect(failures, "first sighting recorded", stored["sources"]["b"], 90)
        record("seven_day", "b", 25, _RESETS_AT, first_reset + 800)
        _expect(failures, "waking session", _effective(), first_reset)
        second_reset = first_reset + _HOUR
        record("seven_day", "a", 1, _RESETS_AT, 2 * second_reset - first_reset - 600)
        _expect(failures, "genuine second reset", _effective(), second_reset)


def _check_render_records_weekly_sample(failures):
    import statusline_lib.render_claude as render_claude_mod

    now = 1_700_000_000.0
    resets_at = now + 3 * 86400
    payload = {
        "session_id": "render-session",
        "model": {"id": "claude-opus-4-8", "display_name": "Opus"},
        "rate_limits": {"seven_day": {"used_percentage": 31, "resets_at": resets_at}},
    }
    walk = dict.fromkeys(
        (
            "read",
            "write",
            "input",
            "output",
            "read_cost",
            "write_cost",
            "input_cost",
            "output_cost",
            "ttl_evictions",
            "ttl_wasted",
            "cost",
            "parent_cost",
            "subagent_cost",
            "user_prompts",
            "assistant_turns",
        ),
        0,
    )
    with _isolated_home() as home, tempfile.TemporaryDirectory() as state:
        render_claude_mod.render_claude_statusline(
            payload, home, walk, now=now, state_directory=state
        )
        path = os.path.join(home, ".claude", ".statusline-quota-history.json")
        with open(path, encoding=_ENCODING) as f:
            sources = json.load(f)["pools"]["seven_day"]["sources"]
        _expect(failures, "render recorded", sources, {"render-session": 31})


def check(failures):
    _check_stale_window_is_ignored(failures)
    _check_past_resets_at_creates_nothing(failures)
    _check_later_window_replaces_entry(failures)
    _check_first_sighting_does_not_raise_high_water(failures)
    _check_render_records_weekly_sample(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: quota history rollover, first sightings and render recording")


if __name__ == "__main__":
    main()

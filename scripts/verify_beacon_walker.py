"""Verify beacon.py render-side walker-dependent paths: format_beacon (hidden
and visible forms, bad eta_seconds) and format_calibrated_eta.

The bias-factor cache checks live in verify_beacon_bias_cache.py and the
beacons-latest disk-cache checks in verify_beacon_latest_cache.py.

Patches _walker_subcommand and _find_beacon_anchors in-process so no real
walker binary is required.

Run from anywhere; imports from `agent-statusline` package by path.
"""

import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import statusline_lib.beacon as _beacon_mod
from scripts._beacon_walker_helpers import strip_ansi
from statusline_lib.beacon import format_beacon, format_calibrated_eta


def _check_format_beacon_hidden(failures):
    """Paths where the beacon column hides or shows the stale marker."""
    rendered, beacon = format_beacon(None)
    if rendered is not None or beacon is not None:
        failures.append(
            f"format_beacon(None) must be (None,None), got ({rendered!r},{beacon!r})"
        )

    _beacon_mod._beacons_latest_cached = lambda session_id: None
    rendered, beacon = format_beacon("some-session")
    if rendered is not None or beacon is not None:
        failures.append(
            f"format_beacon with no walker data must be (None,None), got ({rendered!r},{beacon!r})"
        )

    _beacon_mod._beacons_latest_cached = lambda session_id: {
        "beacon": None,
        "age_seconds": 10,
    }
    rendered, beacon = format_beacon("some-session")
    if rendered is not None or beacon is not None:
        failures.append(
            f"format_beacon with None beacon must be (None,None), got ({rendered!r},{beacon!r})"
        )

    _beacon_mod._beacons_latest_cached = lambda session_id: {
        "beacon": {"kind": "end"},
        "age_seconds": 10,
    }
    rendered, beacon = format_beacon("some-session")
    if rendered is not None or beacon is not None:
        failures.append(
            f"format_beacon with kind=end must be (None,None), got ({rendered!r},{beacon!r})"
        )

    _beacon_mod._beacons_latest_cached = lambda session_id: {
        "beacon": {"kind": "report", "eta_seconds": 60, "summary": "working"},
        "age_seconds": 600,
    }
    _beacon_mod._find_beacon_anchors = lambda _sid: (None, None, None)
    rendered, _ = format_beacon("some-session")
    stripped = strip_ansi(rendered)
    if stripped is None or "stale" not in stripped:
        failures.append(f"format_beacon stale must contain 'stale', got {stripped!r}")
    if stripped is None or "10m" not in stripped:
        failures.append(f"format_beacon stale must show minutes, got {stripped!r}")


def _check_format_beacon(failures):
    original_cached = _beacon_mod._beacons_latest_cached
    original_anchors = _beacon_mod._find_beacon_anchors

    try:
        _check_format_beacon_hidden(failures)

        recent_begin = (datetime.now(timezone.utc) - timedelta(minutes=3)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        recent_step = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime(
            "%Y-%m-%dT%H:%M:%S.000Z"
        )
        _beacon_mod._beacons_latest_cached = lambda session_id: {
            "beacon": {"kind": "report", "eta_seconds": 120, "summary": "in progress"},
            "age_seconds": 30,
        }
        _beacon_mod._find_beacon_anchors = lambda _sid: (recent_begin, recent_step, 120)
        rendered, beacon_out = format_beacon("some-session")
        stripped = strip_ansi(rendered)
        if stripped is None or "turn" not in stripped or "step" not in stripped:
            failures.append(
                f"format_beacon with both anchors must show turn+step, got {stripped!r}"
            )
        if stripped is None or "in progress" not in stripped:
            failures.append(f"format_beacon must include summary, got {stripped!r}")

        _beacon_mod._find_beacon_anchors = lambda _sid: (recent_begin, None, 120)
        rendered, beacon_out = format_beacon("some-session")
        stripped = strip_ansi(rendered)
        if stripped is None or "turn" not in stripped or "step" in stripped:
            failures.append(
                f"format_beacon turn-only: must have 'turn', no 'step'; got {stripped!r}"
            )

        _beacon_mod._find_beacon_anchors = lambda _sid: (None, None, None)
        rendered, beacon_out = format_beacon("some-session")
        stripped = strip_ansi(rendered)
        if stripped is None or "no begin" not in stripped:
            failures.append(
                f"format_beacon with no anchors must show 'no begin', got {stripped!r}"
            )
        if beacon_out != {
            "kind": "report",
            "eta_seconds": 120,
            "summary": "in progress",
        }:
            failures.append(
                f"format_beacon must pass the walker beacon dict through, got {beacon_out!r}"
            )

    finally:
        _beacon_mod._beacons_latest_cached = original_cached
        _beacon_mod._find_beacon_anchors = original_anchors


def _check_format_beacon_bad_eta_seconds(failures):
    """A string eta_seconds (malformed transcript data) must degrade
    gracefully, not raise. _apply_beacon already float()-coerces the same
    field defensively; format_beacon must match."""
    original_cached = _beacon_mod._beacons_latest_cached
    original_anchors = _beacon_mod._find_beacon_anchors
    try:
        _beacon_mod._beacons_latest_cached = lambda session_id: {
            "beacon": {
                "kind": "report",
                "eta_seconds": "not-a-number",
                "summary": "working",
            },
            "age_seconds": 10,
        }
        _beacon_mod._find_beacon_anchors = lambda _sid: (None, None, None)
        try:
            rendered, _beacon_out = format_beacon("some-session")
        except TypeError as exc:
            failures.append(f"format_beacon must not raise on bad eta_seconds: {exc}")
            return
        if rendered is None:
            failures.append("format_beacon with bad eta_seconds must still render")
        elif "~1m" not in strip_ansi(rendered):
            failures.append(
                f"format_beacon with bad eta_seconds should degrade to ~1m, "
                f"got {rendered!r}"
            )
    finally:
        _beacon_mod._beacons_latest_cached = original_cached
        _beacon_mod._find_beacon_anchors = original_anchors


def _check_format_calibrated_eta(failures):
    original_bias = _beacon_mod._bias_factor_cached

    try:
        if format_calibrated_eta(None) is not None:
            failures.append("format_calibrated_eta(None) must return None")
        if format_calibrated_eta(0) is not None:
            failures.append("format_calibrated_eta(0) must return None")
        if format_calibrated_eta(-5) is not None:
            failures.append("format_calibrated_eta(-5) must return None")

        _beacon_mod._bias_factor_cached = lambda period: (5, 1.4)
        if format_calibrated_eta(300) is not None:
            failures.append(
                "format_calibrated_eta with n_pairs=5 must return None (< 20)"
            )

        _beacon_mod._bias_factor_cached = lambda period: (25, None)
        if format_calibrated_eta(300) is not None:
            failures.append("format_calibrated_eta with bias=None must return None")

        _beacon_mod._bias_factor_cached = lambda period: (25, 1.4)
        result = format_calibrated_eta(300)
        if result is None:
            failures.append("format_calibrated_eta valid must not return None")
        elif "7m calibrated" not in result:
            failures.append(
                f"format_calibrated_eta: expected '7m calibrated', got {result!r}"
            )
        elif "1.4" not in result:
            failures.append(
                f"format_calibrated_eta: expected bias factor in output, got {result!r}"
            )

        _beacon_mod._bias_factor_cached = lambda period: (20, 2.0)
        result = format_calibrated_eta(3600)
        if result is None or "120m calibrated" not in result:
            failures.append(
                f"format_calibrated_eta large: expected '120m calibrated', got {result!r}"
            )

    finally:
        _beacon_mod._bias_factor_cached = original_bias


def main():
    failures = []
    _check_format_beacon(failures)
    _check_format_beacon_bad_eta_seconds(failures)
    _check_format_calibrated_eta(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: beacon format paths all verified")


if __name__ == "__main__":
    main()

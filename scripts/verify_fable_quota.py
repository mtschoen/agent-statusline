"""Verify statusline_lib/fable_quota.py - Anthropic Fable weekly quota pool display.

Covers:
  - Host resolution: prefs/env override only, no default (unconfigured is off)
  - URL building: schemes, ports, defaults, path stripping
  - Payload extraction: ISO/unix timestamps, headroom/utilization formats,
    error states, malformed shapes, non-weekly isolation, malformed numeric values
  - Safe float parsing: valid numbers, invalid strings, non-numeric types, None
  - HTTP fetcher: 200, 204, 500, network errors, timeout handling
  - Observed push: rate_limits carried in the POST body, missing rate_limits
    still succeeds, 404/405 falls back to GET /api/quota/providers, other
    failures negative-cache directly without a fallback attempt
  - SWR cache: fresh, stale, missing, corrupt, failure negative-caching with backoff
  - Pace projection: on-target, surplus, deficit, zero utilization, boundary crossings
  - Format output: full with pace, compact without pace, disabled toggles
  - Adapter integration: Claude (render_claude.py), Qwen (qwen.py), Kimi (kimi.py)
  - Refresher dispatch: run_refresh("fable-quota", ...)
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
from datetime import datetime, timezone
from typing import ClassVar
from unittest.mock import call, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.fable_quota as fable_quota
import statusline_lib.pace as pace
from statusline_lib import walk_transcript
from statusline_lib.fable_quota import (
    _dashboard_host,
    _dashboard_url,
    _extract_fable_reading,
    _fable_quota_cached,
    _parse_timestamp,
    _quota_cache_path,
    _safe_float,
    format_fable_quota,
    refresh_fable_quota_cache,
)
from statusline_lib.kimi import render_kimi_statusline
from statusline_lib.pace import _project_pace
from statusline_lib.quota_dashboard import (
    DashboardOutcome,
    read_service_state,
    report_service_unreachable,
    service_status_path,
)
from statusline_lib.qwen import render_qwen_statusline
from statusline_lib.render_claude import render_claude_statusline, transcript_path_for
from statusline_lib.server_jobs import request_refresh, run_refresh

_HTTP_OK = 200
_TEST_HOST = "testhost:8001"
NOW = 1787227200.0
RESET_AT_MIDWEEK = NOW + 3.5 * 86400
RESET_AT_MIDWEEK_ISO = datetime.fromtimestamp(
    RESET_AT_MIDWEEK, tz=timezone.utc
).isoformat()
_REAL_NOW_UNIX = fable_quota._now_unix
_PATCHED_ENV_KEYS = (
    "HOME",
    "USERPROFILE",
    "CLAUDE_CONFIG_DIR",
    "STATUSLINE_PLATFORM",
    "STATUSLINE_PREFS_PATH",
    "STATUSLINE_FABLE_QUOTA",
    "STATUSLINE_FABLE_QUOTA_HOST",
    "SCHOEN_FLEET_REGISTRY_PATH",
    "XDG_CONFIG_HOME",
    "LOCALAPPDATA",
)


class _Fixture:
    def __init__(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="fable-quota-test-")
        self.home = self._temporary.name
        self.prefs_path = os.path.join(self.home, "prefs.json")
        self._saved_env = {}
        self._saved_fable_now = None
        self._saved_pace_now = None

    def __enter__(self):
        for key in _PATCHED_ENV_KEYS:
            self._saved_env[key] = os.environ.pop(key, None)
        os.environ["HOME"] = self.home
        os.environ["USERPROFILE"] = self.home
        os.environ["STATUSLINE_PREFS_PATH"] = self.prefs_path
        os.environ["SCHOEN_FLEET_REGISTRY_PATH"] = os.path.join(
            self.home, "fleet", "hosts.json"
        )
        os.environ["XDG_CONFIG_HOME"] = self.home
        os.environ["LOCALAPPDATA"] = self.home
        self._saved_fable_now = fable_quota._now_unix
        self._saved_pace_now = pace._now_unix
        fable_quota._now_unix = lambda: NOW
        pace._now_unix = lambda: NOW
        return self

    def __exit__(self, *_exc_info):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        fable_quota._now_unix = self._saved_fable_now
        pace._now_unix = self._saved_pace_now
        self._temporary.cleanup()

    def set_env(self, **kwargs):
        for key, value in kwargs.items():
            os.environ[key] = value

    def write_cache(
        self, used_percentage, resets_at_unix=None, cached_at_unix=None, failed=False
    ):
        payload = {
            "used_percentage": used_percentage,
            "resets_at_unix": resets_at_unix,
            "cached_at_unix": cached_at_unix if cached_at_unix is not None else NOW,
            "failed": failed,
        }
        path = _quota_cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)


def _check_quota_ttl_floor(failures):
    """The poll TTL must never drop back below the dashboard's own 60s cache
    TTL: the datum is a seven-day pool that cannot move enough in under a
    minute to justify polling faster than the server refreshes it, and each
    poll below that floor buys nothing while still triggering a live, metered
    Anthropic API call on the server."""
    server_cache_ttl_seconds = 60
    if server_cache_ttl_seconds > fable_quota._QUOTA_TTL_SECONDS:
        failures.append(
            "_QUOTA_TTL_SECONDS "
            f"({fable_quota._QUOTA_TTL_SECONDS}) must be at least the "
            f"server-side cache TTL ({server_cache_ttl_seconds}s)"
        )


def _check_now_unix_and_paths(failures):
    val = _REAL_NOW_UNIX()
    if not isinstance(val, (int, float)) or val <= 0:
        failures.append(f"_now_unix() seam returned {val!r}")
    if ".statusline-fable-quota-cache.json" not in _quota_cache_path():
        failures.append("cache path unexpected")


def _check_safe_float(failures):
    cases = [
        (None, None),
        (42.5, 42.5),
        ("12.75", 12.75),
        ("invalid", None),
        ([], None),
        ({}, None),
    ]
    for v, exp in cases:
        if _safe_float(v) != exp:
            failures.append(f"_safe_float({v!r}): expected {exp!r}")
    if fable_quota._extract_window_metric("invalid") is not None:
        failures.append("_extract_window_metric(non-dict) must return None")


def _extract_fable_metrics(payload):
    return _extract_fable_reading(payload)[:2]


def _check_dashboard_host_resolution(failures):
    """Configuration is the only source; there is deliberately no default.

    A default here was a specific fleet's hostname, so every unconfigured
    machine issued HTTP requests to that box and rendered its quota figure.
    Unset and empty must both resolve to None (field off, no request).
    """
    with _Fixture() as fx:
        if _dashboard_host() is not None:
            failures.append(f"unconfigured host must be None: {_dashboard_host()!r}")
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST="fleetbox:9000")
        if _dashboard_host() != "fleetbox:9000":
            failures.append(f"env host override: got {_dashboard_host()!r}")
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST="   ")
        if _dashboard_host() is not None:
            failures.append(f"blank host must be None: {_dashboard_host()!r}")


def _check_dashboard_url_formatting(failures):
    cases = [
        ("https://fleet.net/api/quota", "https://fleet.net:8001/api/quota/providers"),
        (
            "http://fleet.net:9000/api/quota/providers",
            "http://fleet.net:9000/api/quota/providers",
        ),
        ("barehost", "http://barehost:8001/api/quota/providers"),
        ("host:9999", "http://host:9999/api/quota/providers"),
        # No authority to talk to -> no URL, rather than silently substituting
        # a baked-in fleet hostname.
        ("/path", None),
        ("http://", None),
        ("", None),
        (None, None),
    ]
    for host, exp in cases:
        if _dashboard_url(host) != exp:
            failures.append(f"_dashboard_url({host!r}): expected {exp!r}")


def _check_parse_timestamp(failures):
    cases = [
        (None, None),
        (1700000000, 1700000000.0),
        ("1700000000.5", 1700000000.5),
        ("2026-08-20T12:00:00Z", 1787227200.0),
        ("2026-08-20T12:00:00+00:00", 1787227200.0),
        ("", None),
        ("invalid", None),
        ([], None),
    ]
    for v, exp in cases:
        if _parse_timestamp(v) != exp:
            failures.append(f"_parse_timestamp({v!r}): expected {exp!r}")


def _check_extract_captured_payload(failures):
    sample = {
        "providers": [
            {
                "provider": "google-sub",
                "pool": "default",
                "windows": [{"name": "gemini-5h", "headroom_fraction": 0.5}],
            },
            {
                "provider": "anthropic-sub",
                "pool": "default",
                "windows": [{"name": "seven_day", "headroom_fraction": 0.2}],
            },
            {
                "provider": "anthropic-sub",
                "pool": "fable",
                "windows": [
                    {
                        "name": "seven_day",
                        "headroom_fraction": 0.46,
                        "resets_at": RESET_AT_MIDWEEK_ISO,
                    }
                ],
            },
        ]
    }
    if _extract_fable_metrics(sample) != (54.0, RESET_AT_MIDWEEK):
        failures.append(
            f"captured payload extraction mismatch: got {_extract_fable_metrics(sample)!r}"
        )


def _check_extract_fallback_metrics(failures):
    for w_name, key, val, exp in (
        ("weekly", "used_percentage", 30.0, 30.0),
        ("weekly_scoped", "utilization", 42.0, 42.0),
        ("7d", "used_percent", 15.0, 15.0),
        ("seven_day", "headroom_fraction", 0.75, 25.0),
        ("seven_day", "used_percentage", 33.0, 33.0),
        ("seven_day", "utilization", 44.0, 44.0),
        ("seven_day", "used_percent", 55.0, 55.0),
    ):
        p = {
            "providers": [
                {
                    "provider": "anthropic",
                    "pool": "fable",
                    "windows": [
                        {"name": w_name, key: val, "resets_at": RESET_AT_MIDWEEK}
                    ],
                }
            ]
        }
        if _extract_fable_metrics(p) != (exp, RESET_AT_MIDWEEK):
            failures.append(
                f"window {w_name}/{key}: expected {(exp, RESET_AT_MIDWEEK)}"
            )

    for key, val, exp in (
        ("headroom_fraction", 0.6, 40.0),
        ("used_percentage", 40.0, 40.0),
        ("utilization", 45.0, 45.0),
        ("used_percent", 50.0, 50.0),
    ):
        p = {
            "providers": [
                {
                    "provider": "anthropic",
                    "pool": "fable",
                    "windows": [
                        "invalid",
                        {"name": "five_hour", key: val, "resets_at": RESET_AT_MIDWEEK},
                    ],
                }
            ]
        }
        if _extract_fable_metrics(p) != (exp, None):
            failures.append(f"non-weekly fallback for {key}: expected {(exp, None)}")

    non_weekly_entry_reset = {
        "providers": [
            {
                "provider": "anthropic",
                "pool": "fable",
                "resets_at": RESET_AT_MIDWEEK,
                "windows": [{"name": "five_hour", "used_percentage": 47.0}],
            }
        ]
    }
    if _extract_fable_metrics(non_weekly_entry_reset) != (47.0, None):
        failures.append(
            "entry-level resets_at must not pace a non-weekly window against"
            " the weekly budget"
        )

    weekly_entry_reset = {
        "providers": [
            {
                "provider": "anthropic",
                "pool": "fable",
                "resets_at": RESET_AT_MIDWEEK,
                "windows": [{"name": "seven_day", "used_percentage": 47.0}],
            }
        ]
    }
    if _extract_fable_metrics(weekly_entry_reset) != (47.0, RESET_AT_MIDWEEK):
        failures.append(
            "weekly window without its own resets_at must fall back to the"
            " entry-level resets_at"
        )


def _check_extract_malformed_payloads(failures):
    for bad_w in (
        {"name": "seven_day", "headroom_fraction": "soon"},
        {"name": "seven_day", "headroom_fraction": [1, 2]},
        {"name": "seven_day", "used_percentage": "not-a-number"},
        {"name": "seven_day", "utilization": {}},
        {"name": "seven_day", "used_percent": None},
    ):
        p = {
            "providers": [
                {"provider": "anthropic", "pool": "fable", "windows": [bad_w]}
            ]
        }
        if _extract_fable_metrics(p) != (None, None):
            failures.append(f"bad numeric window {bad_w!r} must return (None, None)")

    top_level = {
        "providers": [
            {
                "provider": "anthropic-sub",
                "pool": "fable",
                "headroom_fraction": 0.40,
                "resets_at": RESET_AT_MIDWEEK,
                "windows": [],
            }
        ]
    }
    if _extract_fable_metrics(top_level) != (60.0, RESET_AT_MIDWEEK):
        failures.append("top-level headroom fallback failed")

    with_none = {
        "providers": [
            {
                "provider": "anthropic-sub",
                "pool": "fable",
                "windows": [
                    None,
                    "x",
                    {
                        "name": "seven_day",
                        "headroom_fraction": 0.46,
                        "resets_at": RESET_AT_MIDWEEK_ISO,
                    },
                ],
            }
        ]
    }
    if _extract_fable_metrics(with_none) != (54.0, RESET_AT_MIDWEEK):
        failures.append("windows with non-dict items failed")

    for invalid in (
        None,
        {},
        {"providers": "no"},
        {"providers": [None, "x", 1]},
        {"providers": [{"provider": "openai", "pool": "fable"}]},
    ):
        if _extract_fable_metrics(invalid) != (None, None):
            failures.append(f"invalid payload {invalid!r} must return (None, None)")


def _check_pace_projection(failures):
    week_sec = 7 * 86400
    with _Fixture():
        if "+0.0h" not in _project_pace(50.0, RESET_AT_MIDWEEK, week_sec):
            failures.append("50% mid-week pace expected +0.0h")
        if "+168.0h" not in _project_pace(25.0, RESET_AT_MIDWEEK, week_sec):
            failures.append("25% mid-week surplus pace expected +168.0h")
        if "-56.0h" not in _project_pace(75.0, RESET_AT_MIDWEEK, week_sec):
            failures.append("75% mid-week deficit pace expected -56.0h")
        for u, r in [
            (0.0, RESET_AT_MIDWEEK),
            (-5.0, RESET_AT_MIDWEEK),
            (None, RESET_AT_MIDWEEK),
            (50.0, None),
            (50.0, NOW - 10),
            (50.0, NOW + 8 * 86400),
        ]:
            if _project_pace(u, r, week_sec) != "":
                failures.append(f"edge case pace ({u!r}, {r!r}) must be empty")


def _check_format_fable_quota(failures):
    with _Fixture() as fx:
        if format_fable_quota() != "":
            failures.append("cold cache must render empty")
        # A configured host is required for anything to render (see
        # _check_dashboard_host_resolution); the unconfigured case above
        # already covers the no-host path.
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        fx.write_cache(54.0, resets_at_unix=RESET_AT_MIDWEEK)
        out = format_fable_quota(show_pace=True)
        if "fable:" not in out or "54%" not in out:
            failures.append(f"warm cache output missing components: {out!r}")
        out_no_pace = format_fable_quota(show_pace=False)
        if (
            "fable:" not in out_no_pace
            or "54%" not in out_no_pace
            or "h" in out_no_pace
        ):
            failures.append(f"show_pace=False output invalid: {out_no_pace!r}")
        for k, v in [
            ("STATUSLINE_FABLE_QUOTA", "off"),
            ("STATUSLINE_FABLE_QUOTA_HOST", "off"),
            ("STATUSLINE_FABLE_QUOTA_HOST", "0"),
        ]:
            fx.set_env(**{k: v})
            if format_fable_quota() != "":
                failures.append(f"{k}={v} must disable output")


def _check_format_fable_quota_cold_with_configured_host(failures):
    """A true cache miss (no cache file at all) with a *configured* host
    must still render empty. Distinct from the unconfigured-host cold-cache
    check above: that one returns '' because _dashboard_host() is None,
    this one returns '' because _fable_quota_cached() itself misses."""
    spawned = []
    with _Fixture() as fx:
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        saved_spawn = fable_quota.request_refresh
        fable_quota.request_refresh = lambda kind, arg: spawned.append((kind, arg))
        try:
            if format_fable_quota() != "":
                failures.append("cold cache with configured host must render empty")
            if spawned != [("fable-quota", None)]:
                failures.append(
                    f"cold cache with configured host must spawn a refresh: {spawned!r}"
                )
        finally:
            fable_quota.request_refresh = saved_spawn


def _check_fable_pace_restarts_after_counter_reset(failures):
    """The dashboard's weekly counter fell mid-window with the reset time
    unchanged: pace is measured from that fall, not from the window start."""
    reset_at = NOW + 53.5 * 3600
    readings = iter([80.0, 3.0, 40.0])

    def fake_fetch(_host, _rate_limits, *, hop, read_timeout):
        used = next(readings)
        entry = {
            "provider": "anthropic-sub",
            "pool": "fable",
            "windows": [
                {
                    "name": "seven_day",
                    "headroom_fraction": 1 - used / 100.0,
                    "resets_at": reset_at,
                }
            ],
        }
        return DashboardOutcome("ok", {"providers": [entry]})

    saved_fetch = fable_quota.fetch_observed_or_providers
    fable_quota.fetch_observed_or_providers = fake_fetch
    try:
        with _Fixture() as fx:
            fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
            fable_quota._now_unix = lambda: NOW - 24 * 3600 - 600
            refresh_fable_quota_cache(None)
            fable_quota._now_unix = lambda: NOW - 24 * 3600 + 600
            pace._now_unix = lambda: fable_quota._now_unix() + 1
            before = format_fable_quota()
            with patch.object(fable_quota, "write_ttl_cache"):
                refresh_fable_quota_cache(None)
                during = format_fable_quota()
            if "80%" not in before or during != before:
                failures.append(
                    f"unpublished refresh changed old Fable render: {before!r} -> {during!r}"
                )
            readings = iter([3.0, 40.0])
            refresh_fable_quota_cache(None)
            fable_quota._now_unix = lambda: NOW
            pace._now_unix = lambda: NOW
            refresh_fable_quota_cache(None)
            out = format_fable_quota()
            expected = f"{100 * 24 / 40 - 24 - 53.5:+.1f}h"
            if expected not in out or "+118" in out:
                failures.append(
                    f"reset-aware fable pace should show {expected}: {out!r}"
                )
    finally:
        fable_quota.fetch_observed_or_providers = saved_fetch


def _check_refresh_with_unusable_host(failures):
    """A configured host that _dashboard_url cannot resolve to any authority
    (see the None cases in _check_dashboard_url_formatting) must short-circuit
    refresh_fable_quota_cache before attempting any request or cache write,
    rather than crash trying to fetch a None URL."""
    with _Fixture() as fx:
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST="/no-authority")
        refresh_fable_quota_cache(None)
        if fable_quota.read_raw_cache(_quota_cache_path()) is not None:
            failures.append("unusable host must not write any cache entry")


class _TestHttpHandler(http.server.BaseHTTPRequestHandler):
    """Stands in for the dashboard. GET /api/quota/providers is the legacy
    route; POST /api/quota/observed is the push-capable route the module now
    tries first. By default POST mirrors GET's response_code/response_body
    (matching the real endpoint's "identical report shape" contract), so
    every pre-existing test that only sets response_code/response_body keeps
    exercising a real success/failure response without change. Setting
    observed_status_override simulates a dashboard that predates the observed
    route (a bare 404/405, independent of the providers response), which is
    what exercises the fallback path. Every POST body received is recorded in
    received_observed_bodies so tests can assert rate_limits was pushed."""

    response_code = _HTTP_OK
    response_body = b"{}"
    observed_status_override: ClassVar[int | None] = None
    received_observed_bodies: ClassVar[list] = []

    def do_GET(self):
        if self.path == "/api/quota/providers":
            self.send_response(self.response_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(self.response_body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/api/quota/observed":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        with contextlib.suppress(ValueError):
            _TestHttpHandler.received_observed_bodies.append(
                json.loads(raw.decode("utf-8")) if raw else {}
            )
        if _TestHttpHandler.observed_status_override is not None:
            self.send_response(_TestHttpHandler.observed_status_override)
            self.end_headers()
            return
        self.send_response(self.response_code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.response_body)

    def log_message(self, format, *args):
        pass


def _check_failure_preserves_stale_value(failures):
    """Stale-beats-blank: a failed refresh over a previously good entry must
    keep serving the stale value while the failure marker bounds how often a
    fresh refresh is requested."""
    with socketserver.TCPServer(("127.0.0.1", 0), _TestHttpHandler) as server:
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for code, body, label in (
                (500, b"error", "failed refresh"),
                (_HTTP_OK, b'{"providers": []}', "fable-pool-absent refresh"),
            ):
                _TestHttpHandler.response_code = code
                _TestHttpHandler.response_body = body
                with _Fixture() as fx:
                    fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=f"127.0.0.1:{port}")
                    fx.write_cache(54.0, resets_at_unix=RESET_AT_MIDWEEK)
                    refresh_fable_quota_cache(0)
                    out = format_fable_quota()
                    if "54%" not in out:
                        failures.append(
                            f"{label} must keep serving the stale value: {out!r}"
                        )
                    cached = _fable_quota_cached(NOW)
                    if cached is None or not cached.get("failed"):
                        failures.append(f"{label} must still mark the entry failed")
        finally:
            server.shutdown()


def _check_observed_push_and_fallback(failures):
    """POST /api/quota/observed is the primary route now: the pushed
    rate_limits must reach the request body, a missing rate_limits must still
    succeed (no rate_limits key, no error), a dashboard that answers 404/405
    on the observed route (predates it) must fall back to the legacy
    GET /api/quota/providers route, and the response is parsed by the exact
    same extraction path either way."""
    with socketserver.TCPServer(("127.0.0.1", 0), _TestHttpHandler) as server:
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            valid = {
                "providers": [
                    {
                        "provider": "anthropic-sub",
                        "pool": "fable",
                        "windows": [
                            {
                                "name": "seven_day",
                                "headroom_fraction": 0.46,
                                "resets_at": RESET_AT_MIDWEEK_ISO,
                            }
                        ],
                    }
                ]
            }
            _TestHttpHandler.response_code = _HTTP_OK
            _TestHttpHandler.response_body = json.dumps(valid).encode("utf-8")
            _TestHttpHandler.observed_status_override = None

            sample_rate_limits = {
                "five_hour": {"used_percentage": 23.5, "resets_at": 1738425600},
                "seven_day": {"used_percentage": 41.2, "resets_at": 1738857600},
            }

            # The pushed rate_limits reach the POST body untouched.
            _TestHttpHandler.received_observed_bodies.clear()
            with _Fixture() as fx:
                fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=f"127.0.0.1:{port}")
                refresh_fable_quota_cache(sample_rate_limits)
                if "54%" not in format_fable_quota():
                    failures.append("observed push: refresh failed to populate cache")
            if _TestHttpHandler.received_observed_bodies != [
                {"rate_limits": sample_rate_limits}
            ]:
                failures.append(
                    "observed push: rate_limits not carried in POST body, got "
                    f"{_TestHttpHandler.received_observed_bodies!r}"
                )

            # Missing rate_limits: no key in the body, still succeeds.
            _TestHttpHandler.received_observed_bodies.clear()
            with _Fixture() as fx:
                fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=f"127.0.0.1:{port}")
                refresh_fable_quota_cache(None)
                if "54%" not in format_fable_quota():
                    failures.append(
                        "observed push: missing rate_limits must still succeed"
                    )
            if _TestHttpHandler.received_observed_bodies != [{}]:
                failures.append(
                    "observed push: missing rate_limits must send no "
                    f"rate_limits key, got {_TestHttpHandler.received_observed_bodies!r}"
                )

            # 404 on the observed route falls back to the legacy GET route.
            for status in (404, 405):
                _TestHttpHandler.observed_status_override = status
                _TestHttpHandler.received_observed_bodies.clear()
                with _Fixture() as fx:
                    fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=f"127.0.0.1:{port}")
                    refresh_fable_quota_cache(sample_rate_limits)
                    if "54%" not in format_fable_quota():
                        failures.append(
                            f"observed {status}: must fall back to GET /providers"
                        )
                if not _TestHttpHandler.received_observed_bodies:
                    failures.append(
                        f"observed {status}: POST must still have been attempted"
                    )
            _TestHttpHandler.observed_status_override = None

            # A non-404/405 observed failure must not retry GET: point the
            # legacy route at a payload that would succeed if it were reached,
            # confirming the failure was negative-cached directly instead.
            _TestHttpHandler.observed_status_override = 500
            _TestHttpHandler.received_observed_bodies.clear()
            with _Fixture() as fx:
                fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=f"127.0.0.1:{port}")
                refresh_fable_quota_cache(sample_rate_limits)
                if format_fable_quota() != "":
                    failures.append(
                        "observed 500: must not fall back to GET /providers"
                    )
                cached = _fable_quota_cached(NOW)
                if cached is None or not cached.get("failed"):
                    failures.append("observed 500: must write failure cache")
            _TestHttpHandler.observed_status_override = None
        finally:
            server.shutdown()


def _check_swr_cache_mechanics(failures):
    spawned = []
    with _Fixture() as fx:
        saved_spawn = request_refresh
        fable_quota.request_refresh = lambda kind, arg: spawned.append((kind, arg))
        try:
            if _fable_quota_cached(NOW) is not None or spawned != [
                ("fable-quota", None)
            ]:
                failures.append("missing cache must spawn and return None")
            spawned.clear()

            fx.write_cache(50.0, cached_at_unix=NOW - 5)
            fresh = _fable_quota_cached(NOW)
            if fresh is None or fresh.get("used_percentage") != 50.0 or spawned:
                failures.append("fresh cache must return entry without spawn")
            spawned.clear()

            fx.write_cache(50.0, cached_at_unix=NOW - 305)
            stale = _fable_quota_cached(NOW)
            if (
                stale is None
                or stale.get("used_percentage") != 50.0
                or spawned != [("fable-quota", None)]
            ):
                failures.append("stale cache must return entry and spawn")
            spawned.clear()

            fx.write_cache(None, cached_at_unix=NOW - 30, failed=True)
            fail_fresh = _fable_quota_cached(NOW)
            if fail_fresh is None or not fail_fresh.get("failed") or spawned:
                failures.append("fresh failure cache must not spawn")
            spawned.clear()

            fx.write_cache(None, cached_at_unix=NOW - 65, failed=True)
            fail_stale = _fable_quota_cached(NOW)
            if (
                fail_stale is None
                or not fail_stale.get("failed")
                or spawned != [("fable-quota", None)]
            ):
                failures.append("stale failure cache must spawn")
        finally:
            fable_quota.request_refresh = saved_spawn


def _check_adapter_integrations(failures):
    with _Fixture() as fx:
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        fx.write_cache(54.0, resets_at_unix=RESET_AT_MIDWEEK)

        for output in _adapter_outputs():
            if "fable:" not in output or "54%" not in output:
                failures.append(f"statusline missing Fable reading: {output!r}")

        claude_payload = _claude_payload()
        walk = walk_transcript(
            transcript_path_for(claude_payload), include_subagents=True
        )
        limits = {"seven_day": {"used_percentage": 40.0, "resets_at": RESET_AT_MIDWEEK}}
        with patch.object(fable_quota, "request_refresh") as refresh:
            fx.write_cache(54.0, cached_at_unix=0)
            for session in ("s1", "s2"):
                payload = {
                    **claude_payload,
                    "session_id": session,
                    "rate_limits": limits,
                }
                render_claude_statusline(payload, "/cwd", walk, NOW)
        arguments = [item.args[1] for item in refresh.call_args_list]
        if len(arguments) < 2 or any(argument != limits for argument in arguments):
            failures.append(
                f"Fable refresh needs the same raw limits for both sessions: {arguments!r}"
            )


def _claude_payload():
    return {
        "session_id": "s1",
        "cwd": "/cwd",
        "model": {"id": "claude-opus-4-8"},
        "rate_limits": {
            "five_hour": {"used_percentage": 12.0, "resets_at": 9_999_999_999},
        },
    }


def _adapter_outputs():
    _l1, qwen_l2 = render_qwen_statusline(
        {"model": "qwen-max", "contextTokens": 1000, "maxContextTokens": 32000},
        "/cwd",
        "⠋",
    )
    kimi_l = render_kimi_statusline(
        {"model": "moonshot-v1", "contextTokens": 500, "maxContextTokens": 32000},
        "/cwd",
        "⠋",
    )
    payload = _claude_payload()
    walk = walk_transcript(transcript_path_for(payload), include_subagents=True)
    return render_claude_statusline(payload, "/cwd", walk, NOW), qwen_l2, kimi_l


_LOCAL_HOST = "http://127.0.0.1:8001"
_OUTAGE = "primary_unreachable"
_FABLE_ROW = {"provider": "anthropic-sub", "pool": "fable", "headroom_fraction": 0.46}
_PRIMARY_REQUEST = call(_TEST_HOST, None, hop="1", read_timeout=10.0)
_LOCAL_REQUEST = call(_LOCAL_HOST, None, hop="local", read_timeout=20.0)


def _check_issue_293_primary_outage(failures):
    reading = DashboardOutcome(
        "ok", {"source": "local-dashboard", "providers": [_FABLE_ROW]}
    )
    refused = DashboardOutcome("connect_error", reason="connection refused")
    with (
        _Fixture() as fx,
        patch.object(fable_quota, "fetch_observed_or_providers") as fetch,
    ):
        fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
        fetch.side_effect = [refused, reading]
        refresh_fable_quota_cache(None)
        status = read_service_state(now=NOW)
        if (status.state, status.source, status.since) != ("offline", "caller", NOW):
            failures.append(
                f"primary connect failure must record caller outage: {status!r}"
            )
        if fetch.call_args_list != [_PRIMARY_REQUEST, _LOCAL_REQUEST]:
            failures.append(
                f"primary connect failure must fall back: {fetch.call_args_list!r}"
            )
        cache = _fable_quota_cached(NOW)
        assert cache is not None, "outage refresh must publish a cache entry"
        if (cache["source"], cache["reason"], cache["since"]) != (
            "local-dashboard",
            _OUTAGE,
            NOW,
        ):
            failures.append(f"fallback must cache outage provenance: {cache!r}")
        for output in (*_adapter_outputs(), format_fable_quota(show_pace=False)):
            if "54%" not in output or "(local since " not in output:
                failures.append(f"missing local quota badge: {output!r}")

        fetch.reset_mock(side_effect=True)
        fetch.return_value = reading
        refresh_fable_quota_cache(None)
        if fetch.call_args_list != [_LOCAL_REQUEST]:
            failures.append(f"open breaker must skip primary: {fetch.call_args_list!r}")

        fetch.reset_mock()
        fable_quota._now_unix = lambda: NOW + 121
        refresh_fable_quota_cache(None)
        if fetch.call_args_list != [_PRIMARY_REQUEST]:
            failures.append(
                f"expired breaker must retry primary: {fetch.call_args_list!r}"
            )
        cache = _fable_quota_cached(NOW)
        assert cache is not None, "primary recovery must publish a cache entry"
        if (cache["source"], cache["reason"], cache["since"]) != (
            "primary",
            None,
            None,
        ):
            failures.append(
                f"primary response must normalize its own local provenance: {cache!r}"
            )
        for output in _adapter_outputs():
            if "54%" not in output or "(local" in output:
                failures.append(
                    f"successful primary response must clear badge: {output!r}"
                )


def _check_primary_non_connect_failure(failures):
    cases = (
        DashboardOutcome("request_error"),
        DashboardOutcome("ok", {"providers": []}),
    )
    for response in cases:
        with (
            _Fixture() as fx,
            patch.object(
                fable_quota, "fetch_observed_or_providers", return_value=response
            ) as fetch,
        ):
            fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
            fx.write_cache(54.0)
            refresh_fable_quota_cache(None)
            cache = _fable_quota_cached(NOW)
            assert cache is not None, (
                "failed primary refresh must publish a cache entry"
            )
            if not cache["failed"] or cache["used_percentage"] != 54:
                failures.append(
                    f"primary request failure must retain stale quota: {cache!r}"
                )
            if fetch.call_args_list != [_PRIMARY_REQUEST] or os.path.exists(
                service_status_path()
            ):
                failures.append(
                    f"primary request failure must not open breaker or query local: {response!r}"
                )


def _check_both_dashboards_down(failures):
    failure = DashboardOutcome("connect_error", reason="connection refused")
    for cached in (None, 54.0):
        with (
            _Fixture() as fx,
            patch.object(
                fable_quota, "fetch_observed_or_providers", return_value=failure
            ) as fetch,
        ):
            fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=_TEST_HOST)
            if cached is not None:
                fx.write_cache(cached)
            refresh_fable_quota_cache(None)
            entry = _fable_quota_cached(NOW)
            assert entry is not None, (
                "failed fallback refresh must publish a cache entry"
            )
            if not entry["failed"] or entry["used_percentage"] != cached:
                failures.append(
                    f"failed fallback must retain last resort cache: {entry!r}"
                )
            if fetch.call_args_list != [_PRIMARY_REQUEST, _LOCAL_REQUEST]:
                failures.append(
                    f"failed fallback must try each dashboard once: {fetch.call_args_list!r}"
                )


def _local_report_cases():
    since = NOW - 86400
    previous_day = datetime.fromtimestamp(since)
    return (
        (
            "warming local",
            _TEST_HOST,
            {"providers": []},
            "local since ",
            True,
            ("local-dashboard", _OUTAGE, NOW),
        ),
        (
            "unknown since",
            _LOCAL_HOST,
            {"reason": _OUTAGE, "providers": []},
            "local",
            True,
            (None, _OUTAGE, None),
        ),
        ("legacy cold", _LOCAL_HOST, {"providers": []}, "", True, (None, None, None)),
        (
            "cold outage without timestamp",
            _LOCAL_HOST,
            {"reason": _OUTAGE, "since": "inf", "providers": [_FABLE_ROW]},
            "(local)",
            False,
            (None, _OUTAGE, "inf"),
        ),
        (
            "row precedence",
            _LOCAL_HOST,
            {
                "source": "primary",
                "reason": _OUTAGE,
                "since": NOW,
                "providers": [
                    {
                        **_FABLE_ROW,
                        "source": "local-dashboard",
                        "reason": "row",
                        "since": since,
                    }
                ],
            },
            f"(local since {previous_day:%a} ",
            False,
            ("local-dashboard", "row", since),
        ),
        (
            "explicit primary",
            _TEST_HOST,
            {
                "source": "primary",
                "reason": _OUTAGE,
                "since": since,
                "providers": [_FABLE_ROW],
            },
            "",
            False,
            ("primary", None, None),
        ),
    )


def _check_local_reports(failures):
    for label, host, payload, badge, failed, provenance in _local_report_cases():
        with (
            _Fixture() as fx,
            patch.object(
                fable_quota,
                "fetch_observed_or_providers",
                return_value=DashboardOutcome("ok", payload),
            ) as fetch,
            patch.object(
                fable_quota, "read_service_state", wraps=read_service_state
            ) as status,
        ):
            fx.set_env(STATUSLINE_FABLE_QUOTA_HOST=host)
            if host == _TEST_HOST:
                report_service_unreachable(now=NOW)
            refresh_fable_quota_cache(None)
            cache = _fable_quota_cached(NOW)
            assert cache is not None, (
                f"{label}: local refresh must publish a cache entry"
            )
            output = format_fable_quota()
            if (badge and badge not in output) or (not badge and "local" in output):
                failures.append(f"{label}: wrong fallback badge in {output!r}")
            actual = tuple(cache.get(key) for key in ("source", "reason", "since"))
            if actual != provenance or cache["failed"] != failed:
                failures.append(
                    f"{label}: wrong cached provenance or failure flag: {cache!r}"
                )
            expected_call = (
                _LOCAL_REQUEST
                if host == _TEST_HOST
                else call(host, None, hop="", read_timeout=20.0)
            )
            if fetch.call_args_list != [expected_call]:
                failures.append(
                    f"{label}: unexpected dashboard request {fetch.call_args_list!r}"
                )
            if host == _LOCAL_HOST and (
                status.called or os.path.exists(service_status_path())
            ):
                failures.append(
                    f"{label}: direct loopback must not report availability"
                )


def _check_disabled_refresh(failures):
    for settings in (
        {},
        {"STATUSLINE_FABLE_QUOTA_HOST": "off"},
        {
            "STATUSLINE_FABLE_QUOTA_HOST": _TEST_HOST,
            "STATUSLINE_FABLE_QUOTA": "off",
        },
    ):
        with (
            _Fixture() as fx,
            patch.object(fable_quota, "read_service_state") as status,
            patch.object(fable_quota, "fetch_observed_or_providers") as fetch,
        ):
            fx.set_env(**settings)
            refresh_fable_quota_cache(None)
            if fetch.called or status.called or os.path.exists(_quota_cache_path()):
                failures.append(f"disabled quota must not refresh: {settings!r}")


def _check_refresher_dispatch(failures):
    calls = []
    saved = fable_quota.refresh_fable_quota_cache
    fable_quota.refresh_fable_quota_cache = lambda arg: calls.append(arg)
    with _Fixture():
        try:
            run_refresh("fable-quota", 0)
        finally:
            fable_quota.refresh_fable_quota_cache = saved
    if calls != [0]:
        failures.append(f"run_refresh dispatch: expected [0], got {calls!r}")


def main():
    failures = []
    _check_quota_ttl_floor(failures)
    _check_now_unix_and_paths(failures)
    _check_safe_float(failures)
    _check_dashboard_host_resolution(failures)
    _check_dashboard_url_formatting(failures)
    _check_parse_timestamp(failures)
    _check_extract_captured_payload(failures)
    _check_extract_fallback_metrics(failures)
    _check_extract_malformed_payloads(failures)
    _check_pace_projection(failures)
    _check_format_fable_quota(failures)
    _check_format_fable_quota_cold_with_configured_host(failures)
    _check_refresh_with_unusable_host(failures)
    _check_fable_pace_restarts_after_counter_reset(failures)
    _check_failure_preserves_stale_value(failures)
    _check_observed_push_and_fallback(failures)
    _check_swr_cache_mechanics(failures)
    _check_adapter_integrations(failures)
    _check_issue_293_primary_outage(failures)
    _check_primary_non_connect_failure(failures)
    _check_both_dashboards_down(failures)
    _check_local_reports(failures)
    _check_disabled_refresh(failures)
    _check_refresher_dispatch(failures)

    if failures:
        for f in failures:
            print(f"FAIL: {f}")
        sys.exit(1)
    print(
        "OK: fable_quota module verified (host resolution, payload extraction, HTTP fetching, SWR cache, pace math, adapter integrations)"
    )


if __name__ == "__main__":
    main()

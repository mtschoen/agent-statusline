"""Render cached Anthropic Fable quota; refresh dashboard data on the worker pool."""

import contextlib
import math
import os
import time
from datetime import datetime

from .base import RESET, YELLOW, app_dir, color_high_bad
from .pace import _project_pace
from .prefs import pref, pref_bool
from .quota_dashboard import dashboard_url as _dashboard_url
from .quota_dashboard import (
    fetch_observed_or_providers,
    is_loopback_host,
    local_dashboard_url,
    read_service_state,
    report_service_unreachable,
)
from .quota_history import FABLE_POOL, record_sample
from .server_jobs import request_refresh
from .ttlcache import read_raw_cache, write_ttl_cache

_WEEK_SECONDS = 7 * 86400
# A five-minute refresh keeps the seven-day pool useful without excessive polling.
_QUOTA_TTL_SECONDS = 300
_QUOTA_FAILURE_TTL_SECONDS = 60
_OUTAGE_REASON = "primary_unreachable"
_PRIMARY_PROVENANCE = {"source": "primary", "reason": None, "since": None}
_LOCAL_READ_TIMEOUT = 20.0
_PRIMARY_READ_TIMEOUT = 10.0
_PREF_HOST = "STATUSLINE_FABLE_QUOTA_HOST"
_PREF_ENABLED = "STATUSLINE_FABLE_QUOTA"
_DISABLED_VALUES = ("0", "off", "false", "no")
_WEEKLY_WINDOW_NAMES = ("seven_day", "weekly", "weekly_scoped", "7d")


def _now_unix():
    """Current unix time. Seam so tests can pin the window/freshness clock."""
    return time.time()


def _quota_cache_path():
    return os.path.join(app_dir(), ".statusline-fable-quota-cache.json")


def _safe_float(value):
    """Safely convert a value to float, or return None on failure."""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _is_weekly_window_name(name):
    """True when window name is one of the recognized weekly window names."""
    return str(name or "").strip().lower() in _WEEKLY_WINDOW_NAMES


def _extract_window_metric(window_dict):
    """Extract used percentage float from a window dict, or None."""
    if not isinstance(window_dict, dict):
        return None
    if window_dict.get("headroom_fraction") is not None:
        hf = _safe_float(window_dict.get("headroom_fraction"))
        if hf is not None:
            return (1.0 - hf) * 100.0
    for key in ("used_percentage", "utilization", "used_percent"):
        if window_dict.get(key) is not None:
            val = _safe_float(window_dict.get(key))
            if val is not None:
                return val
    return None


def _dashboard_host():
    """The configured quota dashboard host, or None when unconfigured.

    Configuration is the only source (see the module docstring): there is no
    default, so an unconfigured machine makes no request at all.
    """
    if not pref_bool(_PREF_ENABLED, default=True):
        return None
    override = pref(_PREF_HOST)
    if override is None:
        return None
    host = override.strip()
    return host if host and host.lower() not in _DISABLED_VALUES else None


def _parse_timestamp(ts_val):
    """Parse a float/int unix timestamp or ISO string into a unix timestamp float, or None."""
    if ts_val is None:
        return None
    if isinstance(ts_val, (int, float)):
        return float(ts_val)
    if isinstance(ts_val, str):
        val = ts_val.strip()
        if not val:
            return None
        with contextlib.suppress(ValueError):
            return float(val)
        with contextlib.suppress(ValueError, TypeError):
            return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    return None


def _extract_entry_metrics(entry):
    """Extract (used_pct, resets_at_unix, window_name) from a single provider
    entry dict; the name is None when the reading is the row's own headroom."""
    windows = entry.get("windows")
    used_pct = None
    resets_at_raw = None
    is_weekly = False
    window_name = None

    if isinstance(windows, list):
        for w in windows:
            if not isinstance(w, dict) or not _is_weekly_window_name(w.get("name")):
                continue
            used_pct = _extract_window_metric(w)
            if used_pct is not None:
                resets_at_raw = w.get("resets_at")
                is_weekly = True
                window_name = w.get("name")
                break

        if used_pct is None:
            for w in windows:
                if not isinstance(w, dict):
                    continue
                used_pct = _extract_window_metric(w)
                if used_pct is not None:
                    resets_at_raw = w.get("resets_at")
                    window_name = w.get("name")
                    is_weekly = _is_weekly_window_name(window_name)
                    break

    if used_pct is None and entry.get("headroom_fraction") is not None:
        hf = _safe_float(entry.get("headroom_fraction"))
        if hf is not None:
            used_pct = (1.0 - hf) * 100.0
            is_weekly = True

    if resets_at_raw is None and is_weekly and entry.get("resets_at") is not None:
        resets_at_raw = entry.get("resets_at")

    if used_pct is not None:
        resets_at_unix = _parse_timestamp(resets_at_raw) if is_weekly else None
        return float(used_pct), resets_at_unix, window_name

    return None, None, None


def _extract_fable_reading(payload):
    """Extract utilization, weekly reset, the matching provider's row and the
    name of the window the reading came from."""
    providers = payload.get("providers") if isinstance(payload, dict) else None
    if not isinstance(providers, list):
        return None, None, {}, None

    first_match = {}
    for entry in providers:
        if (
            not isinstance(entry, dict)
            or str(entry.get("pool")).strip().lower() != "fable"
        ):
            continue
        provider_name = str(entry.get("provider") or "").strip().lower()
        if not provider_name.startswith("anthropic"):
            continue

        first_match = first_match or entry
        used_pct, resets_at_unix, window_name = _extract_entry_metrics(entry)
        if used_pct is not None:
            return used_pct, resets_at_unix, entry, window_name

    return None, None, first_match, None


def _reported_start(usage_starts, window_name):
    """The dashboard's entry for the matched window. Without a window name,
    the only weekly entry, or None when there is not exactly one."""
    if window_name is not None:
        return usage_starts.get(window_name)
    weekly = [
        value for name, value in usage_starts.items() if _is_weekly_window_name(name)
    ]
    return weekly[0] if len(weekly) == 1 else None


def _effective_start(row, window_name, used_pct, resets_at_unix):
    """The instant pace is measured from, or None for the window start.

    A `usage_starts` dict on the row is authoritative: the dashboard samples
    continuously, so local history is neither read nor fed. A dashboard that
    sends none leaves reset detection to quota_history.
    """
    if resets_at_unix is None:
        return None
    now = _now_unix()
    usage_starts = row.get("usage_starts")
    if not isinstance(usage_starts, dict):
        return record_sample(FABLE_POOL, "dashboard", used_pct, resets_at_unix, now)
    start = _reported_start(usage_starts, window_name)
    if (
        isinstance(start, (int, float))
        and not isinstance(start, bool)
        and -math.inf < start < resets_at_unix
        and start <= now
    ):
        return start
    return None


def _write_failure_cache(**provenance):
    """Negative-cache a failed refresh while keeping the last good reading."""
    existing = read_raw_cache(_quota_cache_path())
    if existing is None:
        existing = {"used_percentage": None, "resets_at_unix": None}
    write_ttl_cache(_quota_cache_path(), {**existing, **provenance, "failed": True})


def _fetch_dashboard_reading(host, rate_limits, now):
    if is_loopback_host(host):
        result = fetch_observed_or_providers(
            host, rate_limits, hop="", read_timeout=_LOCAL_READ_TIMEOUT
        )
        return result.payload, {}

    status = read_service_state(now=now)
    if status.state != "offline":
        result = fetch_observed_or_providers(
            host, rate_limits, hop="1", read_timeout=_PRIMARY_READ_TIMEOUT
        )
        if result.kind != "connect_error":
            return result.payload, _PRIMARY_PROVENANCE
        status = report_service_unreachable(reason=result.reason, now=_now_unix())

    result = fetch_observed_or_providers(
        local_dashboard_url(),
        rate_limits,
        hop="local",
        read_timeout=_LOCAL_READ_TIMEOUT,
    )
    return result.payload, {
        "source": "local-dashboard",
        "reason": _OUTAGE_REASON,
        "since": status.since,
    }


def _get_provenance(payload, row, defaults):
    if defaults is _PRIMARY_PROVENANCE:
        return _PRIMARY_PROVENANCE
    source = row.get("source") or payload.get("source") or defaults.get("source")
    if source == "primary":
        return _PRIMARY_PROVENANCE
    return {
        "source": source,
        "reason": row.get("reason") or payload.get("reason") or defaults.get("reason"),
        "since": next(
            (
                since
                for entry in (row, payload, defaults)
                if (since := entry.get("since")) is not None
            ),
            None,
        ),
    }


def refresh_fable_quota_cache(rate_limits):
    """Worker-pool recompute for server_jobs.py's 'fable-quota' kind.
    POSTs the session's rate_limits (falsy when unavailable) to the quota
    dashboard's observed endpoint and updates the local TTL cache from the
    response, falling back to the legacy GET route on an older dashboard.
    A mid-window counter reset moves the pace's starting point, as reported by
    the dashboard or detected locally (see _effective_start). Unreachable endpoint or
    malformed responses are negative-cached under _QUOTA_FAILURE_TTL_SECONDS;
    the last good value is preserved so the field serves stale data through
    transient dashboard failures."""
    host = _dashboard_host()
    if host is None or _dashboard_url(host) is None:
        return
    payload, defaults = _fetch_dashboard_reading(host, rate_limits, _now_unix())
    if payload is None:
        _write_failure_cache()
        return
    used_pct, resets_at_unix, row, window_name = _extract_fable_reading(payload)
    provenance = _get_provenance(payload, row, defaults)
    if used_pct is None:
        _write_failure_cache(
            **(provenance if provenance["reason"] == _OUTAGE_REASON else {})
        )
        return
    start = _effective_start(row, window_name, used_pct, resets_at_unix)
    write_ttl_cache(
        _quota_cache_path(),
        {
            "used_percentage": used_pct,
            "resets_at_unix": resets_at_unix,
            "effective_start_unix": start,
            "failed": False,
            **provenance,
        },
    )


def _fable_quota_cached(now_unix, rate_limits=None):
    """SWR cache read: serve the entry stale-or-fresh and hand recomputation
    to the server's worker pool when it is missing or past the TTL.
    `rate_limits` is threaded through only to carry it to the refresh job
    (the read itself never touches it). Returns None on a true miss."""
    entry = read_raw_cache(_quota_cache_path())
    if entry is not None:
        ttl = _QUOTA_FAILURE_TTL_SECONDS if entry.get("failed") else _QUOTA_TTL_SECONDS
        if now_unix - entry.get("cached_at_unix", 0) >= ttl:
            request_refresh("fable-quota", rate_limits)
        return entry
    request_refresh("fable-quota", rate_limits)
    return None


def _local_label(entry, now):
    outage = entry.get("reason") == _OUTAGE_REASON
    with contextlib.suppress(ValueError, OSError, OverflowError):
        since = _parse_timestamp(entry.get("since"))
        if since is not None and (
            outage or entry.get("source") not in (None, "", "primary")
        ):
            started = datetime.fromtimestamp(since)
            clock = f"{started.hour % 12 or 12}:{started.minute:02d}"
            clock += "am" if started.hour < 12 else "pm"
            if started.date() != datetime.fromtimestamp(now).date():
                clock = f"{started:%a} {clock}"
            return f"local since {clock}"
    return "local" if outage else ""


def format_fable_quota(rate_limits=None, show_pace=True):
    """Line-2 field `fable: P% ±Hh` from the Anthropic Fable weekly quota pool.
    `rate_limits` is the Claude Code stdin payload's `rate_limits` object (the
    `default` pool's windows), pushed through to the dashboard so a fetch it
    would make anyway for the `fable` pool also feeds the `default` pool at no
    extra cost. None on harnesses that carry no such field (Kimi, Qwen, and
    before the first API response). Without a quota reading, only a reported
    local outage renders a label."""
    if _dashboard_host() is None:
        return ""
    now_unix = _now_unix()
    entry = _fable_quota_cached(now_unix, rate_limits)
    if entry is None:
        return ""
    util = entry.get("used_percentage")
    local_label = _local_label(entry, now_unix)
    if util is None:
        if entry.get("reason") == _OUTAGE_REASON:
            return f"fable: {YELLOW}{local_label}{RESET}"
        return ""
    resets_at_unix = entry.get("resets_at_unix")
    pace_part = (
        _project_pace(
            util,
            resets_at_unix,
            _WEEK_SECONDS,
            effective_start=entry.get("effective_start_unix"),
        )
        if show_pace and resets_at_unix
        else ""
    )
    suffix = f" {YELLOW}({local_label}){RESET}" if local_label else ""
    return f"fable: {color_high_bad(util, 75, 90)}{pace_part}{suffix}"

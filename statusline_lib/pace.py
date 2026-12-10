"""Hourly spend cache and quota pace projections."""

import json
import os
from datetime import datetime, timezone

from . import quota_history as history
from .agy_transcript import antigravity_brain_roots
from .base import GREEN, RESET, app_dir, color_high_bad, ramp_color_for
from .prefs import pref
from .project import is_on_target, project_delta
from .server_jobs import request_refresh
from .walker import _walker_root_list, _walker_subcommand

# Current-rate arrow glyphs. Up = current rate is HOTTER than cumulative pace
# (eating your buffer -> slow down); down = cooler (building buffer -> go nuts).
ARROW_UP = "↑"
ARROW_DOWN = "↓"

# On-target reward: both signals within _ON_TARGET_MARGIN_SECONDS of reset-time finish.
# U+FE0E = text-presentation selector; keeps yin-yang monochrome so ANSI green wins.
ON_TARGET_GLYPH = "☯︎"
_ON_TARGET_MARGIN_SECONDS = 4 * 3600


def _now_unix():
    """Current unix time. Seam so tests can pin the window clock."""
    return datetime.now(timezone.utc).timestamp()


_PACE_CACHE_TTL_SECONDS = 15  # 15s: a spend spike becomes visible quickly
# v2: multi-entry ({win_start: {computed_at_unix, hourly}}), so distinct quota
# windows (5h vs weekly) don't evict each other.
_PACE_HOURLY_CACHE_PATH = os.path.join(
    app_dir(), ".statusline-pace-hourly-cache-v2.json"
)
_PACE_CACHE_MAX_ENTRIES = 8


_QUOTA_POOLS = ("gemini", "3p")
# The pace-hourly call runs only in refresh_pace_hourly_cache, on the resident
# server's worker pool, which no render waits on; the walk over a network
# share can take several seconds, so it gets this ceiling instead of the 2 s
# render cap (the one exemption in scripts/_render_budget_exemptions.py).
_BACKGROUND_WALK_TIMEOUT_SECONDS = 30.0


def _pace_roots(pool):
    """The statusline's walker roots, plus every Antigravity brain directory
    not already among them when `pool` names a quota pool. Only Antigravity
    turns count under a pool, so the brain must reach the binary; without a
    pool every turn counts, so the brain stays out of Claude's own needle."""
    roots = _walker_root_list()
    if pool in _QUOTA_POOLS:
        roots += [root for root in antigravity_brain_roots() if root not in roots]
    return roots


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _walk_pace_hourly(win_start_unix, pool=None):
    """Hourly in-window $-burn series from window start to now, from one call
    of `agent-walker pace-hourly`.

    Index 0 is the first hour of the window. Returns [] when no root resolves
    (the binary is not called), and None when the walk fails (no binary, an
    old binary without the subcommand, a timeout, or a malformed reply), so
    the refresher can keep the last good series.
    """
    roots = _pace_roots(pool)
    if not roots:
        return []
    extra_flags = []
    for root in roots[1:]:
        extra_flags += ["--extra-projects-root", root]
    pool_flags = ["--pool", pool] if pool in _QUOTA_POOLS else []
    data = _walker_subcommand(
        "pace-hourly",
        "--win-start",
        repr(float(win_start_unix)),
        "--now",
        repr(_now_unix()),
        "--projects-root",
        roots[0],
        *extra_flags,
        "--no-config",
        *pool_flags,
        timeout=_BACKGROUND_WALK_TIMEOUT_SECONDS,
    )
    hourly = data.get("hourly") if isinstance(data, dict) else None
    if isinstance(hourly, list) and all(_is_number(value) for value in hourly):
        return hourly
    return None


def _read_hourly_entries():
    """The v2 cache's entry dict ({win_start: {computed_at_unix, hourly}});
    {} when absent, unreadable, or not the expected shape (a torn write must
    read as "no data", never crash the render)."""
    try:
        with open(_PACE_HOURLY_CACHE_PATH, encoding="utf-8") as f:
            entries = json.load(f)["entries"]
    except (OSError, ValueError, TypeError, KeyError):
        return {}
    if not isinstance(entries, dict):
        return {}
    # Non-dict values (a torn write, a stray v1 scalar) read as absent.
    return {key: entry for key, entry in entries.items() if isinstance(entry, dict)}


def _hourly_key(win_start_unix, pool):
    start = str(int(win_start_unix))
    return f"{start}:{pool}" if pool else start


def _pace_hourly_cached(win_start_unix, pool=None):
    """Serve stale entries while the server's worker pool refreshes them."""
    entry = _read_hourly_entries().get(_hourly_key(win_start_unix, pool))
    if (
        entry is None
        or _now_unix() - entry.get("computed_at_unix", 0) >= _PACE_CACHE_TTL_SECONDS
    ):
        argument = (win_start_unix, pool) if pool else win_start_unix
        request_refresh("pace-hourly", argument)
    return entry.get("hourly", []) if entry is not None else []


def refresh_pace_hourly_cache(cache_key):
    """Persist the window's hourly series from a resident-server worker."""
    win_start_unix, pool = (
        cache_key if isinstance(cache_key, tuple) else (cache_key, None)
    )
    hourly = _walk_pace_hourly(win_start_unix, pool)
    entries = _read_hourly_entries()
    key = _hourly_key(win_start_unix, pool)
    if hourly is None:
        # A failed walk never replaces a good series with an empty one.
        entry = entries.get(key)
        return entry.get("hourly", []) if entry is not None else []
    entries[key] = {
        "computed_at_unix": _now_unix(),
        "hourly": hourly,
    }
    newest = sorted(entries.items(), key=lambda item: item[1]["computed_at_unix"])
    try:
        with open(_PACE_HOURLY_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({"entries": dict(newest[-_PACE_CACHE_MAX_ENTRIES:])}, f)
    except OSError:
        # Best-effort persist; failure just means the next render respawns.
        pass
    return hourly


def _fmt_delta_hours(seconds):
    sign = "+" if seconds >= 0 else "-"
    return f"{sign}{abs(seconds) / 3600:.1f}h"


def _delta_color(delta, warn_threshold):
    """Gradient on surplus seconds: solid green at/above warn_threshold, ramps
    through yellow to red at 0 (or negative). Higher surplus is better, so
    warn_threshold is the green edge and 0 the red edge."""
    return ramp_color_for(delta, warn_threshold, 0)


def _fmt_delta(delta, warn_threshold):
    return f"{_delta_color(delta, warn_threshold)}{_fmt_delta_hours(delta)}{RESET}"


def _rate_arrow(cumulative_delta, current_rate_delta, warn_threshold):
    """Colored arrow from the current-rate signal, or '' if unavailable.

    Direction: up when the current rate is hotter than the cumulative pace
    (lands earlier -> eating buffer), down when cooler. Color: the current-rate
    delta's own threshold verdict.
    """
    if current_rate_delta is None:
        return ""
    direction = ARROW_UP if current_rate_delta < cumulative_delta else ARROW_DOWN
    return f"{_delta_color(current_rate_delta, warn_threshold)}{direction}{RESET}"


def _weekly_deltas(util, resets_at_unix, period_seconds, pool=None, source=None):
    """(cumulative_delta, current_rate_delta, warn_threshold, elapsed) for the
    weekly window, or None when there isn't enough data. Deltas are seconds vs
    reset (positive = surplus), measured from a recorded mid-window counter
    reset when there is one. Shared by the wk: number and the needle.
    """
    if util is None or util <= 0 or not resets_at_unix:
        return None
    start = history.effective_window_start(
        history.WEEKLY_POOL if source is not None else None,
        resets_at_unix,
        period_seconds,
        source,
    )
    if start is None:
        return None
    now = _now_unix()
    elapsed, remaining = now - start, resets_at_unix - now
    if elapsed <= 0 or remaining <= 0:
        return None
    warn_threshold = 0.05 * period_seconds
    win_start = resets_at_unix - period_seconds
    hourly = history.post_reset_hourly(
        _pace_hourly_cached(win_start, pool), win_start, start
    )
    cumulative_delta, current_rate_delta = project_delta(
        hourly, util, elapsed, remaining, period_seconds
    )
    if cumulative_delta is None:
        return None
    return cumulative_delta, current_rate_delta, warn_threshold, elapsed


def weekly_needle(rate_limits):
    """The relocated subscription needle: colored current-rate arrow, or the
    on-target yin-yang, computed from the weekly window. "" when unavailable.

    STATUSLINE_VERBOSE_PACE renders both numeric deltas instead of the glyph.
    """
    try:
        rl = rate_limits or {}
        w = rl.get("seven_day") or {}
        deltas = _weekly_deltas(
            w.get("used_percentage"),
            w.get("resets_at"),
            7 * 86400,
            w.get("pool"),
            w.get("source"),
        )
        if deltas is None:
            return ""
        cumulative_delta, current_rate_delta, warn_threshold, elapsed = deltas
        verbose = pref("STATUSLINE_VERBOSE_PACE") not in (None, "", "0")
        if verbose and current_rate_delta is not None:
            return (
                f" {_fmt_delta(cumulative_delta, warn_threshold)}"
                f"/{_fmt_delta(current_rate_delta, warn_threshold)}"
            )
        if is_on_target(
            cumulative_delta,
            current_rate_delta,
            elapsed,
            margin_seconds=_ON_TARGET_MARGIN_SECONDS,
        ):
            return f"{GREEN}{ON_TARGET_GLYPH}{RESET}"
        return _rate_arrow(cumulative_delta, current_rate_delta, warn_threshold)
    except Exception:
        return ""


# Below this weekly utilization the util/$ calibration is too noisy to trust, so
# the adaptive target falls back to the flat default (the needle guards the same
# early-window noise with its warmup prior, see project.project_delta).
_WEEKLY_TARGET_MIN_UTIL_PCT = 1.0


def weekly_sustainable_rate(rate_limits):
    """Adaptive weekly target burn in funny-money $/min, or None when not derivable.

    The "rate you can sustain from now to land exactly on your weekly quota at
    reset": remaining quota dollars over the time left in the window. The quota's
    dollar size is calibrated from util% over the funny-money $ burned since the
    window opened or its counter was last reset (the calibration project_delta
    uses). Reuses the 15s-cached hourly series, so this is normally a cache hit.

    Returns None (caller falls back to the flat default) when there is no weekly
    quota, utilization is below the noise floor or at/over 100%, the reset is
    already past, or the window holds no spend to calibrate against. Malformed
    rate_limits degrade to None rather than raising into the render path.
    """
    try:
        rl = rate_limits or {}
        w = rl.get("seven_day") or {}
        util = w.get("used_percentage")
        resets_at = w.get("resets_at")
        if util is None or util < _WEEKLY_TARGET_MIN_UTIL_PCT or not resets_at:
            return None
        remaining = resets_at - _now_unix()
        if remaining <= 0:
            return None
        win_start = resets_at - 7 * 86400
        start = history.effective_window_start(
            history.WEEKLY_POOL if w.get("source") is not None else None,
            resets_at,
            7 * 86400,
            w.get("source"),
        )
        if start is None:
            return None
        hourly = history.post_reset_hourly(
            _pace_hourly_cached(win_start, w.get("pool")), win_start, start
        )
        window_spend = sum(hourly) if hourly else 0.0
        if window_spend <= 0:
            return None
        quota_dollars = window_spend / (util / 100.0)
        remaining_dollars = quota_dollars - window_spend
        if remaining_dollars <= 0:
            # util at/over 100%: the whole weekly quota is already spent.
            return None
        return remaining_dollars / (remaining / 60.0)
    except Exception:
        return None


# Past this weekly utilization the window is close enough to running out that an
# absolute "hits 100% at <clock>" beats the relative +Hh pace number on line 2;
# below it the field stays hidden. ">90%" -> show strictly above 90.
_WEEKLY_EXHAUSTION_MIN_UTIL_PCT = 90.0


def _fmt_local_clock(unix_ts):
    """`unix_ts` as a local 12-hour clock, weekday-prefixed only when it is not
    today: "6:00pm" today, "Tue 6:00pm" otherwise. strftime's %I/%p are avoided
    (%I zero-pads the hour and %p casing/availability vary by platform), so the
    12-hour parts are assembled by hand for stable cross-platform output."""
    dt = datetime.fromtimestamp(unix_ts, tz=timezone.utc).astimezone()
    hour12 = dt.hour % 12 or 12
    ampm = "am" if dt.hour < 12 else "pm"
    clock = f"{hour12}:{dt.minute:02d}{ampm}"
    today = datetime.fromtimestamp(_now_unix(), tz=timezone.utc).astimezone().date()
    if dt.date() == today:
        return clock
    return f"{dt:%a} {clock}"


def weekly_exhaustion(rate_limits):
    """Line-3 field "wk 100% ~<clock>": the local time the weekly quota is
    projected to reach 100% at the *current* burn rate, tinted to match line 2's
    weekly quota % (red past 90% -- running out this early means the quota burned
    too fast). "" unless utilization is past _WEEKLY_EXHAUSTION_MIN_UTIL_PCT AND
    the current-rate forecast lands 100% before the window resets -- if you are
    on pace to make it to reset you will not run out, so nothing is shown.

    Mirrors weekly_needle's degrade-not-raise contract: malformed rate_limits
    yields no field rather than crashing the statusline.
    """
    try:
        rl = rate_limits or {}
        w = rl.get("seven_day") or {}
        util = w.get("used_percentage")
        resets_at = w.get("resets_at")
        if util is None or util <= _WEEKLY_EXHAUSTION_MIN_UTIL_PCT or not resets_at:
            return ""
        deltas = _weekly_deltas(
            util, resets_at, 7 * 86400, w.get("pool"), w.get("source")
        )
        if deltas is None:
            return ""
        _cumulative, current_rate_delta, _warn_threshold, _elapsed = deltas
        if current_rate_delta is None or current_rate_delta >= 0:
            # No live-rate calibration, or the forecast lands at/after reset.
            return ""
        exhaustion_unix = resets_at + current_rate_delta
        # Same hue as line 2's weekly quota % (format_quota's color_high_bad).
        color = ramp_color_for(util, 75, 90)
        return f"{color}wk 100% ~{_fmt_local_clock(exhaustion_unix)}{RESET}"
    except Exception:
        return ""


def _project_pace(
    util,
    resets_at_unix,
    period_seconds,
    use_trailing=False,
    pool=None,
    effective_start=None,
    source=None,
):
    """Returns ' <+-Hh>' (colored cumulative pace) or '' if not enough data.

    `effective_start` is the start published with a non-trailing quota sample;
    `pool` is the walker quota pool.
    The current-rate arrow and on-target glyph belong to the burn-rate field
    (pace.weekly_needle). This function renders only the cumulative-pace
    number, for both the 5h and the weekly window.
    """
    if util is None or util <= 0 or not resets_at_unix:
        return ""
    try:
        if not use_trailing:
            window_start = resets_at_unix - period_seconds
            start = window_start
            if (
                isinstance(effective_start, (int, float))
                and window_start <= effective_start < resets_at_unix
            ):
                start = effective_start
            now = _now_unix()
            elapsed, remaining = now - start, resets_at_unix - now
            if elapsed <= 0 or remaining <= 0:
                return ""
            warn_threshold = 0.05 * period_seconds
            delta = 100.0 * elapsed / util - elapsed - remaining
            return f" {_fmt_delta(delta, warn_threshold)}"
        deltas = _weekly_deltas(util, resets_at_unix, period_seconds, pool, source)
        if deltas is None:
            return ""
        cumulative_delta, _current, warn_threshold, _elapsed = deltas
        return f" {_fmt_delta(cumulative_delta, warn_threshold)}"
    except Exception:
        return ""


def format_quota(rate_limits, show_pace=True):
    """Returns space-joined '5h: P% +Hh wk: P% +Hh', omitting unavailable windows.

    `show_pace=False` (compact mode) drops the +Hh pace projection, leaving the
    bare '5h: P% wk: P%' utilization figures.
    """
    rl = rate_limits or {}
    parts = []
    for win_key, period_seconds, label, use_trailing in (
        ("five_hour", 5 * 3600, "5h", False),
        ("seven_day", 7 * 86400, "wk", True),
    ):
        w = rl.get(win_key) or {}
        util = w.get("used_percentage")
        if util is None:
            continue
        pct_part = color_high_bad(util, 75, 90)
        proj_part = (
            _project_pace(
                util,
                w.get("resets_at"),
                period_seconds,
                use_trailing,
                w.get("pool"),
                source=w.get("source"),
            )
            if show_pace
            else ""
        )
        parts.append(f"{label}: {pct_part}{proj_part}")
    return " ".join(parts)

"""Mid-window quota reset detection for the pace math.

A provider can zero a pool's usage counter while the window's reset time stays
the same. Pace measured from the window start then averages the new, small
usage over the whole window, so one heavy day reads as a huge surplus. This
module keeps a tiny persisted history per pool (the window's reset time, the
highest utilization seen since the last reset, the last value each source
reported) so the pace code can measure from the moment the reset was seen.

State files, one per pool so a slow Fable write never delays the weekly
sample on the render path: `<app_dir>/.statusline-quota-history.json` (weekly)
and `<app_dir>/.statusline-quota-history-fable.json` (Fable). Until the Fable
file holds an entry, the one in the weekly file (the earlier shared layout) is
read. Both files have the same shape:

    {"pools": {"<pool>": {"resets_at": <int, rounded to the minute>,
                          "effective_start_unix": <float or null>,
                          "high_water": <float>,
                          "sources": {"<source id>": <last util seen>},
                          "sampled_at": {"<source id>": <unix time of its
                                                         last stored sample>},
                          "post_reset_sources": [<source id>]}}}

Detection is per source. The weekly pool's source is the Claude Code session
id, and each session's `rate_limits` is only as fresh as its last API response,
so an idle session keeps repeating an old value. A session's own value only
falls when the counter was really reset; comparing values across sessions would
read a stale lower value as a reset. Before the first detected reset, that own
drop is sufficient evidence. Afterwards, the pool high-water guard plus the
post-reset source list prevent an idle session's catch-up from moving the
reset later. A source's first post-reset sample only makes it eligible for
reset-aware projections; its next changed sample can provide fresh evidence.

The reset happened somewhere between the detecting source's previous sample
and the sample that shows the drop, so it is stamped midway between them; a
source with no earlier sample time gets the detecting sample's time.

An idle session also keeps reporting the previous window's reset time across
the weekly rollover. A sample starts a new window only when its reset time is
later than the stored one; a sample with an earlier reset time, or one that is
not in the future at `now_unix`, is ignored entirely (no state change, no write).

Reads happen on the render path (a small file, like the prefs file); writes
happen only when the state changed, except that an unchanged sample refreshes
its source's sample time at most once per `_SAMPLE_TIME_INTERVAL_SECONDS`.
All failures degrade to "no history".
"""

import os
import threading

from .base import app_dir
from .ttlcache import read_raw_cache, write_ttl_cache

WEEKLY_POOL = "seven_day"
FABLE_POOL = "fable"

_RESET_DROP_POINTS = 2.0
_MAX_SOURCES = 64
_SAMPLE_TIME_INTERVAL_SECONDS = 60.0
_HOUR_SECONDS = 3600.0
_WEEK_SECONDS = 7 * 86400
_LOCKS = {WEEKLY_POOL: threading.Lock(), FABLE_POOL: threading.Lock()}


def _history_path(pool):
    suffix = "-fable" if pool == FABLE_POOL else ""
    return os.path.join(app_dir(), f".statusline-quota-history{suffix}.json")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _minute(unix_time):
    return round(unix_time / 60.0) * 60


def _read_pools(path):
    """The stored {pool: entry} dict; {} when absent, torn or the wrong shape."""
    state = read_raw_cache(path)
    pools = state.get("pools") if state else None
    return pools if isinstance(pools, dict) else {}


def _read_entry(pool):
    """The pool's stored entry from its own file, else from the weekly file
    (where every pool used to live); {} when neither has one."""
    pools = _read_pools(_history_path(pool))
    if pool not in pools:
        pools = _read_pools(_history_path(WEEKLY_POOL))
    return pools.get(pool, {})


def _write_entry(pool, entry):
    path = _history_path(pool)
    write_ttl_cache(path, {"pools": {**_read_pools(path), pool: entry}})


def _valid_entry(entry):
    return (
        isinstance(entry, dict)
        and _is_number(entry.get("resets_at"))
        and _is_number(entry.get("high_water"))
        and isinstance(entry.get("sources"), dict)
    )


def _sample_times(entry):
    """The entry's {source: last sample time}, created or repaired in place."""
    times = entry.get("sampled_at")
    if not isinstance(times, dict):
        times = entry["sampled_at"] = {}
    return times


def _sample_time_is_due(entry, source, now_unix):
    last = _sample_times(entry).get(source)
    return not _is_number(last) or abs(now_unix - last) >= _SAMPLE_TIME_INTERVAL_SECONDS


def _reset_estimate(previous_sample_unix, now_unix):
    if _is_number(previous_sample_unix) and previous_sample_unix < now_unix:
        return (previous_sample_unix + now_unix) / 2
    return now_unix


def _advance(entry, source, util, now_unix):
    """Apply one changed sample to a same-window entry in place."""
    previous = entry["sources"].get(source)
    times = _sample_times(entry)
    reset_start = entry.get("effective_start_unix")
    post_reset_sources = entry.setdefault("post_reset_sources", [])
    if previous is not None and util != previous:
        dropped = util <= previous - _RESET_DROP_POINTS
        if _is_number(reset_start) and source not in post_reset_sources:
            post_reset_sources.append(source)
        elif dropped and (
            not _is_number(reset_start)
            or util <= entry["high_water"] - _RESET_DROP_POINTS
        ):
            entry["effective_start_unix"] = _reset_estimate(times.get(source), now_unix)
            entry["high_water"] = util
            entry["post_reset_sources"] = [source]
        elif _is_number(reset_start):
            entry["high_water"] = max(entry["high_water"], util)
    entry["sources"].pop(source, None)
    entry["sources"][source] = util
    times[source] = now_unix
    while len(entry["sources"]) > _MAX_SOURCES:
        oldest = next(iter(entry["sources"]))
        entry["sources"].pop(oldest)
        times.pop(oldest, None)


def record_sample(pool, source, util, resets_at_unix, now_unix):
    """Fold one sample into history and return its detected reset, if any."""
    window = _minute(resets_at_unix)
    if resets_at_unix <= now_unix:
        return None
    with _LOCKS[pool]:
        stored = _read_entry(pool)
        known = _valid_entry(stored)
        if known and window < stored["resets_at"]:
            return None
        if not known or window > stored["resets_at"]:
            entry = {
                "resets_at": window,
                "effective_start_unix": None,
                "high_water": util,
                "sources": {source: util},
                "sampled_at": {source: now_unix},
            }
        elif stored["sources"].get(source) == util:
            if not _sample_time_is_due(stored, source, now_unix):
                return stored.get("effective_start_unix")
            entry = stored
            _sample_times(entry)[source] = now_unix
        else:
            entry = stored
            _advance(entry, source, util, now_unix)
        _write_entry(pool, entry)
        return entry.get("effective_start_unix")


def set_effective_start(pool, start_unix, now_unix):
    """Set (or, with None, clear) the current window's reset time by hand.
    Returns None, or why nothing was written. No source is marked post-reset,
    so each one qualifies on its next changed sample, as after a detection."""
    with _LOCKS[pool]:
        entry = _read_entry(pool)
        if not _valid_entry(entry) or entry["resets_at"] <= now_unix:
            return "no current window recorded on this host yet"
        window_start = entry["resets_at"] - _WEEK_SECONDS
        if start_unix is not None and not window_start <= start_unix <= now_unix:
            return "the time must be inside the current window and not in the future"
        entry["effective_start_unix"] = start_unix
        entry["post_reset_sources"] = []
        _write_entry(pool, entry)
    return None


def record_weekly_rate_limits(rate_limits, session_id, now_unix):
    """Record the Claude Code `rate_limits` weekly window under `session_id`;
    a missing or non-numeric utilization or reset time records nothing."""
    window = (rate_limits or {}).get("seven_day")
    if not session_id or not isinstance(window, dict):
        return
    util = window.get("used_percentage")
    resets_at = window.get("resets_at")
    if _is_number(util) and _is_number(resets_at):
        record_sample(WEEKLY_POOL, str(session_id), util, resets_at, now_unix)


def effective_window_start(pool, resets_at_unix, period_seconds, source=None):
    """Unix time pace is measured from, or None for an ineligible source."""
    window_start = resets_at_unix - period_seconds
    entry = _read_entry(pool) if pool else {}
    if not _valid_entry(entry) or entry["resets_at"] != _minute(resets_at_unix):
        return window_start
    start = entry.get("effective_start_unix")
    if not _is_number(start) or not window_start <= start < resets_at_unix:
        return window_start
    if source is not None and source not in entry.get("post_reset_sources", []):
        return None
    return start


def post_reset_hourly(hourly, window_start_unix, effective_start_unix):
    """Whole hourly buckets after the effective start. A reset within an hour
    drops that bucket because its pre-reset spend cannot be separated."""
    offset = effective_start_unix - window_start_unix
    first = int(offset // _HOUR_SECONDS)
    if offset % _HOUR_SECONDS:
        first += 1
    return hourly[first:]

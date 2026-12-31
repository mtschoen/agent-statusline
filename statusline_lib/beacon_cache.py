"""Stale-while-revalidate disk-cache wrapping the beacons-latest walker
lookup.

Split out of beacon.py (which owns the beacon-anchor transcript scan and the
beacons-history bias cache) purely to keep that module under the complexity
gate's line-count threshold -- this file's only concern is the on-disk cache
in front of `_walker_subcommand("beacons-latest", ...)`.

Render-perf ratchet step 2 (PLAN.md) TTL-cached the parsed payload, but a
cache miss still paid the walker subprocess inline (~15-60ms depending on
session size). Render-perf ratchet step 3 moves the miss/stale path onto the
in-process refresh pattern (statusline_lib/server_jobs.py), same as the pace/
spend transcript walks: the render always serves whatever the cache holds --
a hidden beacon column beats a blocked render -- and a stale/missing entry
hands recomputation to the resident server's worker pool via request_refresh.

Imports:
  base        -- for state_dir, sanitize_state_key, app_dir, claude_directory
  server_jobs -- for request_refresh (in-process cache recompute)
  ttlcache    -- for read_raw_cache / refresh_ttl_cache mechanics
  walker      -- for _walker_subcommand
"""

import os
import threading
import time
from collections import OrderedDict

from .base import app_dir, claude_directory, sanitize_state_key
from .base import state_dir as _resolve_state_dir
from .server_jobs import request_refresh
from .ttlcache import read_raw_cache, refresh_ttl_cache
from .walker import _walker_subcommand

# Independent knob from gitref.py's _GIT_REF_CACHE_TTL_SECONDS -- the two
# happen to share the same 2.5s value today, but they cache unrelated things
# (beacon payloads vs. git refs) and may reasonably diverge later.
_BEACON_LATEST_CACHE_TTL_SECONDS = 2.5
# Keep recent failure deadlines in memory, separate from successful payloads.
# Evict the oldest failure if many distinct session caches fail in one server.
_MAX_RETRY_DEADLINES = 256
_retry_deadlines: OrderedDict[str, float] = OrderedDict()
_retry_lock = threading.Lock()


def _beacon_latest_cache_path(session_id, state_dir=None):
    return os.path.join(
        _resolve_state_dir(state_dir),
        f"beacons-latest-{sanitize_state_key(session_id)}.json",
    )


def projects_root_flags():
    """agent-walker reads ~/.claude/projects and does not know
    CLAUDE_CONFIG_DIR, so a Claude render under that variable names the root."""
    if not os.environ.get("CLAUDE_CONFIG_DIR") or app_dir() != claude_directory():
        return []
    return ["--projects-root", os.path.join(claude_directory(), "projects")]


def _beacons_latest_cached(session_id, state_dir=None):
    """Return the beacons-latest walker payload for `session_id`, stale
    included, never a synchronous walker call. Cached ages advance by the
    time on disk without modifying the cache bytes. A stale or missing entry
    is served too (None on a true miss, which hides the column). A stale or
    missing entry requests a worker refresh unless a recent failure is cooling down.
    """
    path = _beacon_latest_cache_path(session_id, state_dir)
    cached = read_raw_cache(path)
    data = None
    if cached is not None:
        now = time.time()
        cached_at = cached.get("cached_at_unix", 0)
        data = cached.get("data")
        if isinstance(data, dict) and data.get("age_seconds") is not None:
            data = dict(data)
            data["age_seconds"] += max(0, now - cached_at)
        if now - cached_at < _BEACON_LATEST_CACHE_TTL_SECONDS:
            return data
    with _retry_lock:
        if time.monotonic() >= _retry_deadlines.get(path, float("-inf")):
            request_refresh("beacon-latest", session_id)
    return data


# Walker reply fields that differ on every call for the same beacon.
_PER_CALL_KEYS = ("age_seconds", "elapsed_ms")


def _beacon_identity(entry):
    data = entry.get("data")
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k not in _PER_CALL_KEYS}
    return data


def refresh_beacon_latest_cache(session_id):
    """Recompute `session_id`'s beacons-latest payload and persist it for the
    render's cached read. Runs on the server's worker pool
    (server_jobs.run_refresh), never on the render path.

    --no-config: this session's transcript is on THIS machine by definition;
    the SMB extra roots cost 170-190ms per render vs ~55ms local-only.
    """
    state_dir = _resolve_state_dir(None)
    path = _beacon_latest_cache_path(session_id, state_dir)
    data = _walker_subcommand(
        "beacons-latest",
        "--session-id",
        session_id,
        "--no-config",
        *projects_root_flags(),
    )
    if data is None:
        # Start the cooldown when the failed lookup finishes, without a disk write.
        with _retry_lock:
            _retry_deadlines[path] = time.monotonic() + _BEACON_LATEST_CACHE_TTL_SECONDS
            _retry_deadlines.move_to_end(path)
            if len(_retry_deadlines) > _MAX_RETRY_DEADLINES:
                _retry_deadlines.popitem(last=False)
        return None
    refresh_ttl_cache(path, {"data": data}, _beacon_identity)
    with _retry_lock:
        _retry_deadlines.pop(path, None)
    return data

"""Verify beacon_cache.py's TTL disk-cache for beacons-latest and the local-only
walk of its refresher (refresh_beacon_latest_cache).

Same stale-while-revalidate contract as the bias-factor cache (see
verify_beacon_bias_cache.py): the render never invokes the walker; the worker
pool's entry point does.

Patches _walker_subcommand in-process so no real walker binary is required.

Run from anywhere; imports from `agent-statusline` package by path.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import statusline_lib.beacon_cache as _beacon_cache_mod
from scripts._beacon_walker_helpers import TEXT_ENCODING, SpawnRecorder, strip_ansi
from statusline_lib.beacon import format_beacon


def _check_beacons_latest_walk_is_local_only(failures):
    """refresh_beacon_latest_cache (the worker pool's entry point) must
    pass --no-config for the same reason the bias walk does: the session
    transcript it looks up always lives on THIS machine, and the SMB extra
    roots measured 170-190ms per render vs ~55ms local-only -- paid on EVERY
    render, uncached (found via profile: 0.5s of a 0.63s warm render was
    this one call).

    Render-perf ratchet step 3 (PLAN.md) moved the walker call off the
    render path entirely (_beacons_latest_cached never invokes it -- see
    _check_beacons_latest_cache_mechanics), so this now exercises the
    refresher directly rather than format_beacon end to end.

    refresh_beacon_latest_cache doesn't take a state_dir seam (the cache dir
    is an implementation detail it never needs), so isolation here goes
    through the CLAUDE_STATE_DIR env var that base.state_dir() honors -- the
    same mechanism scripts/verify_render_timer.py's subprocess end-to-end
    checks use, just via env var instead of a spawned process.
    """
    captured = []

    def fake_walker(*args, **kw):
        captured.append(args)
        return

    original_walker = _beacon_cache_mod._walker_subcommand
    original_env = os.environ.get("CLAUDE_STATE_DIR")
    _beacon_cache_mod._walker_subcommand = fake_walker
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CLAUDE_STATE_DIR"] = tmp
            _beacon_cache_mod.refresh_beacon_latest_cache("some-session-id")
    finally:
        _beacon_cache_mod._walker_subcommand = original_walker
        if original_env is None:
            os.environ.pop("CLAUDE_STATE_DIR", None)
        else:
            os.environ["CLAUDE_STATE_DIR"] = original_env

    if not captured:
        failures.append("refresh_beacon_latest_cache should invoke the walker")
    elif "--no-config" not in captured[0]:
        failures.append(
            f"beacons-latest must pass --no-config (local roots only); got {captured[0]!r}"
        )


def _check_beacons_latest_cache_hit_skips_spawn(failures, tmpdir):
    """Render-perf ratchet step 2+3 (PLAN.md): beacons-latest costs
    ~15-60ms/render, uncached. A cache hit within the TTL must not touch the
    walker OR spawn a refresh. A payload without age_seconds is returned
    verbatim; an age present in the payload advances with the cache's time on
    disk. The cache is pre-seeded directly (fresh timestamp):
    _beacons_latest_cached never computes inline, so a first-ever read for a
    session with no prior entry is itself a miss, not a hit."""
    fresh_data = {"beacon": {"kind": "report", "eta_seconds": 90, "summary": "first"}}
    cache_path = _beacon_cache_mod._beacon_latest_cache_path(
        "cache-hit-session", state_dir=tmpdir
    )
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(
            {
                "cached_at_unix": datetime.now(timezone.utc).timestamp(),
                "data": fresh_data,
            },
            f,
        )

    calls = []
    _beacon_cache_mod._walker_subcommand = lambda *args, **kw: (
        calls.append(1) or {"beacon": {"kind": "report"}, "age_seconds": 999}
    )
    spawn = SpawnRecorder()
    original_spawn = _beacon_cache_mod.request_refresh
    _beacon_cache_mod.request_refresh = spawn
    try:
        data = _beacon_cache_mod._beacons_latest_cached(
            "cache-hit-session", state_dir=tmpdir
        )
    finally:
        _beacon_cache_mod.request_refresh = original_spawn
    if calls:
        failures.append(
            f"a fresh cache hit must not call the walker; got {len(calls)} calls"
        )
    if spawn.calls:
        failures.append(
            f"a fresh cache hit must not spawn a refresh; got {spawn.calls!r}"
        )
    if data != fresh_data:
        failures.append(
            f"a cache hit must return the cached payload verbatim; got {data!r}"
        )


def _check_beacons_latest_cache_expiry_serves_stale_and_spawns(failures, tmpdir):
    cache_path = _beacon_cache_mod._beacon_latest_cache_path(
        "expiring-session", state_dir=tmpdir
    )
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    stale_ts = (
        datetime.now(timezone.utc).timestamp()
        - _beacon_cache_mod._BEACON_LATEST_CACHE_TTL_SECONDS
        - 1
    )
    stale_data = {"beacon": {"kind": "report", "summary": "stale-but-served"}}
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump({"cached_at_unix": stale_ts, "data": stale_data}, f)

    spawn = SpawnRecorder()
    original_spawn = _beacon_cache_mod.request_refresh
    _beacon_cache_mod.request_refresh = spawn
    try:
        data = _beacon_cache_mod._beacons_latest_cached(
            "expiring-session", state_dir=tmpdir
        )
    finally:
        _beacon_cache_mod.request_refresh = original_spawn
    if data != stale_data:
        failures.append(f"an expired entry must still be served stale; got {data!r}")
    if spawn.calls != [("beacon-latest", "expiring-session")]:
        failures.append(f"an expired entry must spawn a refresh; got {spawn.calls!r}")


def _check_beacons_latest_cache_corrupt_file_degrades(failures, tmpdir):
    cache_path = _beacon_cache_mod._beacon_latest_cache_path(
        "corrupt-session", state_dir=tmpdir
    )
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        f.write("not-json")

    spawn = SpawnRecorder()
    original_spawn = _beacon_cache_mod.request_refresh
    _beacon_cache_mod.request_refresh = spawn
    try:
        data = _beacon_cache_mod._beacons_latest_cached(
            "corrupt-session", state_dir=tmpdir
        )
    finally:
        _beacon_cache_mod.request_refresh = original_spawn
    if data is not None:
        failures.append(
            f"a corrupt cache file must degrade to None (hidden column), not crash;"
            f" got {data!r}"
        )
    if spawn.calls != [("beacon-latest", "corrupt-session")]:
        failures.append(
            f"a corrupt cache file must spawn a refresh; got {spawn.calls!r}"
        )


def _check_refresh_beacon_latest_cache_writes(failures, tmpdir):
    """refresh_beacon_latest_cache (the worker pool's entry point) runs
    the walker and persists the result where the render's cached read can
    serve it. It resolves state_dir internally (matches gitref's
    refresher), so isolation goes through CLAUDE_STATE_DIR."""
    _beacon_cache_mod._walker_subcommand = lambda *args, **kw: {
        "beacon": {"kind": "report", "summary": "recovered"}
    }
    original_env = os.environ.get("CLAUDE_STATE_DIR")
    os.environ["CLAUDE_STATE_DIR"] = tmpdir
    try:
        data = _beacon_cache_mod.refresh_beacon_latest_cache("refreshed-session")
    finally:
        if original_env is None:
            os.environ.pop("CLAUDE_STATE_DIR", None)
        else:
            os.environ["CLAUDE_STATE_DIR"] = original_env
    beacon = (data or {}).get("beacon") or {}
    if beacon.get("summary") != "recovered":
        failures.append(
            f"refresh_beacon_latest_cache must return the fresh data; got {data!r}"
        )


def _check_refresh_beacon_latest_cache_keeps_last_good(failures, tmpdir):
    """A failed walker call (None) must not overwrite the last good payload,
    and a cold failure must leave no cache file (renders no beacon)."""
    good = {
        "beacon": {"kind": "report", "eta_seconds": 120, "summary": "good"},
        "age_seconds": 10,
    }
    original_env = os.environ.get("CLAUDE_STATE_DIR")
    os.environ["CLAUDE_STATE_DIR"] = tmpdir
    try:
        path = _beacon_cache_mod._beacon_latest_cache_path("keep-session", tmpdir)
        _beacon_cache_mod._walker_subcommand = lambda *args, **kw: good
        _beacon_cache_mod.refresh_beacon_latest_cache("keep-session")
        with open(path, "rb") as handle:
            before = handle.read()
        _beacon_cache_mod._walker_subcommand = lambda *args, **kw: None
        with mock.patch.object(_beacon_cache_mod.time, "monotonic") as retry_clock:
            retry_clock.return_value = 100.0
            _beacon_cache_mod.refresh_beacon_latest_cache("keep-session")
            _beacon_cache_mod.refresh_beacon_latest_cache("cold-session")
            cold_path = _beacon_cache_mod._beacon_latest_cache_path(
                "cold-session", tmpdir
            )
            if os.path.exists(cold_path):
                failures.append("a cold failed refresh must not write a cache file")
            with (
                mock.patch.object(
                    _beacon_cache_mod.time,
                    "time",
                    return_value=_beacon_cache_mod.time.time() + 600,
                ),
                mock.patch.object(_beacon_cache_mod, "request_refresh") as request,
            ):
                retry_clock.return_value = 102.0
                rendered, _ = format_beacon("keep-session")
                if strip_ansi(rendered) != "⏱ stale 10m":
                    failures.append("a retained reply must age across the stale cutoff")
                if format_beacon("cold-session") != (None, None):
                    failures.append("a cold failed refresh must hide the beacon")
                if request.called:
                    failures.append(
                        "failed beacon lookups must not requeue within 2.5s"
                    )
                request.reset_mock()
                retry_clock.return_value = 102.5
                format_beacon("keep-session")
                format_beacon("cold-session")
                if request.call_args_list != [
                    mock.call("beacon-latest", "keep-session"),
                    mock.call("beacon-latest", "cold-session"),
                ]:
                    failures.append("failed beacon lookups must requeue after 2.5s")
                request.reset_mock()
                with mock.patch.object(_beacon_cache_mod, "_MAX_RETRY_DEADLINES", 2):
                    retry_clock.return_value = 103.0
                    _beacon_cache_mod.refresh_beacon_latest_cache("cold-session")
                    _beacon_cache_mod.refresh_beacon_latest_cache("keep-session")
                    _beacon_cache_mod.refresh_beacon_latest_cache("other-session")
                format_beacon("keep-session")
                format_beacon("cold-session")
                if request.call_args_list != [
                    mock.call("beacon-latest", "cold-session")
                ]:
                    failures.append("the oldest failure must give way at the retry cap")
        with open(path, "rb") as handle:
            after = handle.read()
        if before != after:
            failures.append("a failed refresh must leave the last good cache untouched")
        cached = _beacon_cache_mod.read_raw_cache(path)
        if cached is None:
            failures.append("the retained cache must remain readable")
        _beacon_cache_mod._walker_subcommand = lambda *args, **kw: {"beacon": None}
        _beacon_cache_mod.refresh_beacon_latest_cache("keep-session")
        cached = _beacon_cache_mod.read_raw_cache(path)
        if cached is None:
            failures.append("a successful no-beacon reply must leave a readable cache")
        elif cached.get("data") != {"beacon": None}:
            failures.append("a successful no-beacon reply must replace old data")
    finally:
        if original_env is None:
            os.environ.pop("CLAUDE_STATE_DIR", None)
        else:
            os.environ["CLAUDE_STATE_DIR"] = original_env


def _check_beacons_latest_cache_distinct_sessions(failures, tmpdir):
    """Two session ids rendering concurrently must not clobber each other's
    cache entry (each gets its own per-session file)."""
    path_a = _beacon_cache_mod._beacon_latest_cache_path("session-a", state_dir=tmpdir)
    path_b = _beacon_cache_mod._beacon_latest_cache_path("session-b", state_dir=tmpdir)
    if path_a == path_b:
        failures.append(
            "distinct session ids must map to distinct cache files (concurrent-safe keying)"
        )


def _check_beacons_latest_cache_mechanics(failures):
    original_walker = _beacon_cache_mod._walker_subcommand
    try:
        with tempfile.TemporaryDirectory() as base:
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_beacons_latest_cache_hit_skips_spawn(failures, tmpdir)
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_beacons_latest_cache_expiry_serves_stale_and_spawns(
                    failures, tmpdir
                )
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_beacons_latest_cache_corrupt_file_degrades(failures, tmpdir)
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_refresh_beacon_latest_cache_writes(failures, tmpdir)
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_refresh_beacon_latest_cache_keeps_last_good(failures, tmpdir)
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                _check_beacons_latest_cache_distinct_sessions(failures, tmpdir)
    finally:
        _beacon_cache_mod._walker_subcommand = original_walker


def _check_an_unchanged_beacon_is_not_rewritten(failures):
    """The walker's age and elapsed time differ on every call. The beacon
    itself does not, so the file stays as it is while the reader still gets
    the newest age; a new beacon is written."""
    reply = {"beacon": {"kind": "report", "summary": "idle"}, "age_seconds": 10}
    now = [1_000_000.0]
    with (
        tempfile.TemporaryDirectory() as tmpdir,
        mock.patch.dict(os.environ, {"CLAUDE_STATE_DIR": tmpdir}),
        mock.patch.object(
            _beacon_cache_mod, "_walker_subcommand", lambda *a, **kw: dict(reply)
        ),
        mock.patch.object(_beacon_cache_mod, "request_refresh", SpawnRecorder()),
        mock.patch("time.time", lambda: now[0]),
    ):
        path = _beacon_cache_mod._beacon_latest_cache_path("idle-session", tmpdir)

        def contents():
            with open(path, "rb") as handle:
                return handle.read()

        _beacon_cache_mod.refresh_beacon_latest_cache("idle-session")
        before = contents()
        now[0] += 60.0
        reply.update(age_seconds=70, elapsed_ms=5)
        _beacon_cache_mod.refresh_beacon_latest_cache("idle-session")
        if contents() != before:
            failures.append("an unchanged beacon must not be rewritten")
        served = _beacon_cache_mod._beacons_latest_cached("idle-session", tmpdir)
        if served.get("age_seconds") != 70:
            failures.append(f"the newest age must be served; got {served!r}")
        reply["beacon"] = {"kind": "report", "summary": "new"}
        _beacon_cache_mod.refresh_beacon_latest_cache("idle-session")
        if contents() == before:
            failures.append("a new beacon must be written")
        reply.clear()
        _beacon_cache_mod._walker_subcommand = lambda *a, **kw: []
        _beacon_cache_mod.refresh_beacon_latest_cache("idle-session")
        if _beacon_cache_mod.read_raw_cache(path).get("data") != []:
            failures.append("a reply of a different shape must be written")


def main():
    failures = []
    _check_beacons_latest_walk_is_local_only(failures)
    _check_beacons_latest_cache_mechanics(failures)
    _check_an_unchanged_beacon_is_not_rewritten(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: beacons-latest cache paths all verified")


if __name__ == "__main__":
    main()

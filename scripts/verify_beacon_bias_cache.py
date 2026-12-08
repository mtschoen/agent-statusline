"""Verify beacon.py's bias-factor cache: _bias_factor_cached and
refresh_bias_factor_cache.

_bias_factor_cached follows the same stale-while-revalidate contract as
_git_ref_raw_cached (gitref.py) and _beacons_latest_cached (beacon_cache.py,
see verify_beacon_latest_cache.py): the render never walks the fleet inline. A
fresh entry is served, a stale/missing entry is served too (neutral (0, None)
on a true miss) while a refresh is requested via server_jobs.request_refresh,
and refresh_bias_factor_cache (the worker pool's entry point) actually runs
the walker and persists the result.

Patches _walker_subcommand in-process so no real walker binary is required.

Run from anywhere; imports from `agent-statusline` package by path.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import statusline_lib.beacon as _beacon_mod
from scripts._beacon_walker_helpers import TEXT_ENCODING, SpawnRecorder


def _check_bias_cache_fresh_hit_skips_spawn(failures, tmpdir):
    """A fresh cache entry is served with no spawn and no walker call."""
    cache_path = os.path.join(tmpdir, "bias-cache-fresh.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    period = 604800
    key = str(period)
    fresh = {
        key: {
            "computed_at_unix": datetime.now(timezone.utc).timestamp() - 1,
            "period_seconds": period,
            "n_pairs": 8,
            "bias_factor": 0.8,
        }
    }
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(fresh, f)

    calls = []
    _beacon_mod._walker_subcommand = lambda *_a, **_kw: calls.append(1)
    spawn = SpawnRecorder()
    original_spawn = _beacon_mod.request_refresh
    _beacon_mod.request_refresh = spawn
    try:
        n, bias = _beacon_mod._bias_factor_cached(period)
    finally:
        _beacon_mod.request_refresh = original_spawn
    if (n, bias) != (8, 0.8):
        failures.append(f"fresh hit: expected (8, 0.8), got ({n!r}, {bias!r})")
    if calls:
        failures.append(f"fresh hit must not call the walker; got {len(calls)} calls")
    if spawn.calls:
        failures.append(f"fresh hit must not spawn a refresh; got {spawn.calls!r}")


def _check_bias_cache_stale_serves_and_spawns(failures, tmpdir):
    """A stale entry (validly keyed, TTL expired) is still served, and a
    refresh is requested -- the render must never recompute inline."""
    cache_path = os.path.join(tmpdir, "bias-cache-stale.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    period = 604800
    key = str(period)
    stale = {
        key: {
            "computed_at_unix": datetime.now(timezone.utc).timestamp()
            - _beacon_mod._BIAS_CACHE_TTL_SECONDS
            - 1,
            "period_seconds": period,
            "n_pairs": 5,
            "bias_factor": 0.5,
        }
    }
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(stale, f)

    calls = []
    _beacon_mod._walker_subcommand = lambda *_a, **_kw: calls.append(1)
    spawn = SpawnRecorder()
    original_spawn = _beacon_mod.request_refresh
    _beacon_mod.request_refresh = spawn
    try:
        n, bias = _beacon_mod._bias_factor_cached(period)
    finally:
        _beacon_mod.request_refresh = original_spawn
    if (n, bias) != (5, 0.5):
        failures.append(f"stale serve: expected (5, 0.5), got ({n!r}, {bias!r})")
    if calls:
        failures.append(
            f"stale entry must not walk inline -- got {len(calls)} walker calls"
        )
    if spawn.calls != [("bias-factor", period)]:
        failures.append(f"stale entry must spawn a refresh; got {spawn.calls!r}")


def _check_bias_cache_miss_and_wrong_period_serve_neutral_and_spawn(failures, tmpdir):
    """No entry at all, and a validly-keyed entry for a DIFFERENT period, both
    read as "no data yet" -- (0, None), which format_calibrated_eta already
    treats as "hide the field" -- while requesting a refresh, never walking
    inline. Covers absent-file, corrupt-JSON, and wrong-period-key cases."""
    period = 604800
    for label, seed in (
        ("absent", None),
        ("corrupt", "not-json"),
        (
            "wrong-period",
            json.dumps(
                {
                    "999": {
                        "computed_at_unix": datetime.now(timezone.utc).timestamp() - 1,
                        "period_seconds": 999,
                        "n_pairs": 7,
                        "bias_factor": 0.7,
                    }
                }
            ),
        ),
    ):
        cache_path = os.path.join(tmpdir, f"bias-cache-{label}.json")
        _beacon_mod._BIAS_CACHE_PATH = cache_path
        if seed is not None:
            with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
                f.write(seed)

        calls = []
        _beacon_mod._walker_subcommand = lambda *_a, _calls=calls, **_kw: _calls.append(
            1
        )
        spawn = SpawnRecorder()
        original_spawn = _beacon_mod.request_refresh
        _beacon_mod.request_refresh = spawn
        try:
            n, bias = _beacon_mod._bias_factor_cached(period)
        finally:
            _beacon_mod.request_refresh = original_spawn
        if (n, bias) != (0, None):
            failures.append(f"{label}: expected (0, None), got ({n!r}, {bias!r})")
        if calls:
            failures.append(f"{label} must not walk inline; got {len(calls)} calls")
        if spawn.calls != [("bias-factor", period)]:
            failures.append(f"{label} must spawn a refresh; got {spawn.calls!r}")


def _check_refresh_bias_factor_cache_writes(failures, tmpdir):
    """refresh_bias_factor_cache (the worker pool's entry point) runs the
    walker and persists the result where the render's cached read can serve
    it, merging into (not clobbering) other periods' entries. A walker
    failure is negative-cached (failed=True) under the longer TTL so a
    slow/unreachable walker doesn't trigger a fresh refresh every render."""
    cache_path = os.path.join(tmpdir, "bias-cache-refresh.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    # Seed an unrelated period's entry that must survive the write.
    other_period_entry = {
        "300": {
            "computed_at_unix": datetime.now(timezone.utc).timestamp(),
            "period_seconds": 300,
            "n_pairs": 42,
            "bias_factor": 2.2,
        }
    }
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(other_period_entry, f)

    _beacon_mod._walker_subcommand = lambda *_a, **_kw: {
        "n_pairs": 25,
        "bias_factor": 1.4,
    }
    n, bias = _beacon_mod.refresh_bias_factor_cache(604800)
    if n != 25 or abs(bias - 1.4) > 0.001:
        failures.append(
            f"refresh_bias_factor_cache must return the fresh values; got ({n!r},{bias!r})"
        )
    with open(cache_path, encoding=TEXT_ENCODING) as f:
        cache = json.load(f)
    if "300" not in cache:
        failures.append("refresh_bias_factor_cache must not clobber other periods")
    written_entry = cache.get("604800") or {}
    if written_entry.get("n_pairs") != 25:
        failures.append(
            f"refresh_bias_factor_cache did not persist its write: {cache!r}"
        )

    # A walker failure (None) must be negative-cached with failed=True.
    _beacon_mod._walker_subcommand = lambda *_a, **_kw: None
    n2, bias2 = _beacon_mod.refresh_bias_factor_cache(604800)
    if (n2, bias2) != (0, None):
        failures.append(
            f"refresh_bias_factor_cache walker failure: expected (0, None), got ({n2!r},{bias2!r})"
        )
    with open(cache_path, encoding=TEXT_ENCODING) as f:
        cache = json.load(f)
    failure_entry = cache.get("604800") or {}
    if not failure_entry.get("failed"):
        failures.append("a walker failure must be negative-cached (failed=True)")


def _check_bias_cache_never_waits_on_slow_walker(failures, tmpdir):
    """The decisive regression proof for the 2026-07-26 fix: with a walker
    that costs 1.5 simulated seconds (the real incident was a
    beacons-history call stuck near its 2s timeout under contention) and a
    completely cold/absent bias cache, _bias_factor_cached must return
    without paying that cost.

    The cost is charged to a fake clock rather than slept, so the elapsed
    figure below is a pure function of whether the walker ran inline: no
    wall clock is read, and a loaded machine cannot change the answer. The
    fake walker also means this never depends on the real
    agent-walker.exe happening to be fast, which would pass either way."""
    cache_path = os.path.join(tmpdir, "bias-cache-slow-walker.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    clock = [0.0]

    def slow_walker(*_a, **_kw):
        clock[0] += 1.5
        return {"n_pairs": 25, "bias_factor": 1.4}

    _beacon_mod._walker_subcommand = slow_walker
    spawn = SpawnRecorder()
    original_spawn = _beacon_mod.request_refresh
    _beacon_mod.request_refresh = spawn
    try:
        started = clock[0]
        n, bias = _beacon_mod._bias_factor_cached(604800)
        elapsed = clock[0] - started
    finally:
        _beacon_mod.request_refresh = original_spawn
    if (n, bias) != (0, None):
        failures.append(
            f"cold cache with a slow walker must still serve neutral (0, None)"
            f" immediately, not wait on it; got ({n!r}, {bias!r})"
        )
    if elapsed >= 1.0:
        failures.append(
            f"_bias_factor_cached charged {elapsed:.2f}s of walker time despite"
            f" a cold cache -- it must never run the walker inline (regression"
            f" to the 2026-07-26 bug); the fake walker's 1.5s cost should never"
            f" be paid by the caller"
        )
    if spawn.calls != [("bias-factor", 604800)]:
        failures.append(
            f"the slow walker must be handed to a requested refresh, not"
            f" called synchronously; spawn calls: {spawn.calls!r}"
        )


def _check_refresh_bias_factor_cache_unwritable_path(failures, tmpdir):
    """An unwritable cache path must not raise out of the refresher (same
    best-effort contract as every other refresher's cache write)."""
    _beacon_mod._BIAS_CACHE_PATH = os.path.join(tmpdir, "no_such_dir", "cache.json")
    _beacon_mod._walker_subcommand = lambda *_a, **_kw: {
        "n_pairs": 15,
        "bias_factor": 1.2,
    }
    n, bias = _beacon_mod.refresh_bias_factor_cache(604800)
    if n != 15 or abs(bias - 1.2) > 0.001:
        failures.append(
            f"refresh_bias_factor_cache with unwritable cache must still return"
            f" values; got ({n!r},{bias!r})"
        )


def _check_bias_cache_alternating_periods(failures, tmpdir):
    """Two periods interleaved must each keep their own cache entry, not
    thrash each other -- a single-entry (non-keyed) cache would have a fresh
    write for period B evict period A's still-fresh entry outright, forcing
    a respawn on every alternating call even though each period's own entry
    was well within TTL. Neither period is stale here, so no spawn at all is
    expected."""
    cache_path = os.path.join(tmpdir, "bias-cache-alternating.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    period_a, period_b = 604800, 300
    now = datetime.now(timezone.utc).timestamp()
    seeded = {
        str(period_a): {
            "computed_at_unix": now - 1,
            "period_seconds": period_a,
            "n_pairs": 30,
            "bias_factor": 1.0,
        },
        str(period_b): {
            "computed_at_unix": now - 1,
            "period_seconds": period_b,
            "n_pairs": 30,
            "bias_factor": 2.0,
        },
    }
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(seeded, f)

    spawn = SpawnRecorder()
    original_spawn = _beacon_mod.request_refresh
    _beacon_mod.request_refresh = spawn
    try:
        n_a1, bias_a1 = _beacon_mod._bias_factor_cached(period_a)
        n_b1, bias_b1 = _beacon_mod._bias_factor_cached(period_b)
        # Re-querying A right after B must hit A's own cached entry, not
        # recompute/re-spawn just because B was queried in between.
        n_a2, bias_a2 = _beacon_mod._bias_factor_cached(period_a)
        n_b2, bias_b2 = _beacon_mod._bias_factor_cached(period_b)
    finally:
        _beacon_mod.request_refresh = original_spawn

    if spawn.calls:
        failures.append(
            f"alternating fresh periods must never spawn a refresh; got {spawn.calls!r}"
        )
    if (n_a1, bias_a1) != (30, 1.0) or (n_a2, bias_a2) != (30, 1.0):
        failures.append(
            f"period A's cached value must be stable; got ({n_a1!r},{bias_a1!r})"
            f" then ({n_a2!r},{bias_a2!r})"
        )
    if (n_b1, bias_b1) != (30, 2.0) or (n_b2, bias_b2) != (30, 2.0):
        failures.append(
            f"period B's cached value must be stable; got ({n_b1!r},{bias_b1!r})"
            f" then ({n_b2!r},{bias_b2!r})"
        )


def _check_bias_cache_stale_period_spawns_only_its_own_key(failures, tmpdir):
    """A stale period A alongside a still-fresh period B must spawn a refresh
    keyed to A specifically, and must not disturb or re-trigger a spawn for
    B's entry."""
    cache_path = os.path.join(tmpdir, "bias-cache-mixed-freshness.json")
    _beacon_mod._BIAS_CACHE_PATH = cache_path
    period_a, period_b = 604800, 300
    now = datetime.now(timezone.utc).timestamp()
    seeded = {
        str(period_a): {
            "computed_at_unix": now - _beacon_mod._BIAS_CACHE_TTL_SECONDS - 1,
            "period_seconds": period_a,
            "n_pairs": 5,
            "bias_factor": 0.5,
        },
        str(period_b): {
            "computed_at_unix": now - 1,
            "period_seconds": period_b,
            "n_pairs": 30,
            "bias_factor": 2.0,
        },
    }
    with open(cache_path, "w", encoding=TEXT_ENCODING) as f:
        json.dump(seeded, f)

    spawn = SpawnRecorder()
    original_spawn = _beacon_mod.request_refresh
    _beacon_mod.request_refresh = spawn
    try:
        n_a, bias_a = _beacon_mod._bias_factor_cached(period_a)
        n_b, bias_b = _beacon_mod._bias_factor_cached(period_b)
    finally:
        _beacon_mod.request_refresh = original_spawn

    if (n_a, bias_a) != (5, 0.5):
        failures.append(
            f"stale period A must still be served stale; got ({n_a!r},{bias_a!r})"
        )
    if (n_b, bias_b) != (30, 2.0):
        failures.append(f"fresh period B must be unaffected; got ({n_b!r},{bias_b!r})")
    if spawn.calls != [("bias-factor", period_a)]:
        failures.append(
            f"only the stale period must spawn, keyed to itself; got {spawn.calls!r}"
        )


def _check_bias_factor_cached(failures):
    original_walker = _beacon_mod._walker_subcommand
    original_cache_path = _beacon_mod._BIAS_CACHE_PATH
    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            _check_bias_cache_fresh_hit_skips_spawn(failures, tmpdir)
            _check_bias_cache_stale_serves_and_spawns(failures, tmpdir)
            _check_bias_cache_miss_and_wrong_period_serve_neutral_and_spawn(
                failures, tmpdir
            )
            _check_refresh_bias_factor_cache_writes(failures, tmpdir)
            _check_refresh_bias_factor_cache_unwritable_path(failures, tmpdir)
            _check_bias_cache_alternating_periods(failures, tmpdir)
            _check_bias_cache_stale_period_spawns_only_its_own_key(failures, tmpdir)
            _check_bias_cache_never_waits_on_slow_walker(failures, tmpdir)
        finally:
            _beacon_mod._walker_subcommand = original_walker
            _beacon_mod._BIAS_CACHE_PATH = original_cache_path


def _check_bias_history_walk_is_local_only(failures):
    """The beacons-history walk -- now only reachable via
    refresh_bias_factor_cache, the worker pool's entry point; the render
    path itself (_bias_factor_cached) never calls the walker at all -- must
    pass --no-config so it never touches the SMB extra roots from
    walker-roots.json: measured 8-38s over the network mount vs 0.5s local,
    against a 5s subprocess timeout -- every cache miss stalled a render for
    the full timeout and then failed. Bias calibration is local-machine
    semantics, so local-only is also more correct."""
    captured = []

    def fake_walker(*args, **kw):
        captured.append(args)
        return {"n_pairs": 3, "bias_factor": 1.5}

    original_walker = _beacon_mod._walker_subcommand
    original_path = _beacon_mod._BIAS_CACHE_PATH
    _beacon_mod._walker_subcommand = fake_walker
    try:
        with tempfile.TemporaryDirectory() as tmp:
            _beacon_mod._BIAS_CACHE_PATH = os.path.join(tmp, "bias.json")
            _beacon_mod.refresh_bias_factor_cache(604800)
    finally:
        _beacon_mod._walker_subcommand = original_walker
        _beacon_mod._BIAS_CACHE_PATH = original_path

    if not captured:
        failures.append("bias refresh should invoke the walker")
    elif "--no-config" not in captured[0]:
        failures.append(
            f"beacons-history must pass --no-config (local roots only); got {captured[0]!r}"
        )


def main():
    failures = []
    _check_bias_history_walk_is_local_only(failures)
    _check_bias_factor_cached(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: beacon bias-factor cache all verified")


if __name__ == "__main__":
    main()

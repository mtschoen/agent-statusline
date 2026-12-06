"""Verify the stale-while-revalidate contract for pace._pace_hourly_cached:
it must never walk transcript roots inline - it serves the cache, stale
included, and delegates recomputation to the resident server's worker pool
via server_jobs.request_refresh. Sibling: verify_spend_refresh.py (the
burnrate spend cache's identical contract).

Run from anywhere; imports from `agent-statusline` by path.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.pace as pace

_WIN_START = 1_748_000_000.0
_NOW = _WIN_START + 7200.0
_TEXT_ENCODING = "utf-8"


class _SpawnRecorder:
    """Stands in for server_jobs.request_refresh; records (kind, argument)."""

    def __init__(self):
        self.calls = []

    def __call__(self, kind, argument):
        self.calls.append((kind, argument))
        return True


def _pace_cache_entry(win_start, computed_at, hourly):
    return {
        "entries": {
            str(int(win_start)): {
                "computed_at_unix": computed_at,
                "hourly": hourly,
            }
        }
    }


def _pin_pace(tmp, now, spawn, cache_payload=None):
    """Point pace at a temp cache file (optionally pre-seeded), a pinned
    clock, a recording spawner, and a walk stub that fails the test if the
    render path ever calls it inline. Returns the state to restore."""
    cache_path = os.path.join(tmp, "pace-cache-v2.json")
    if cache_payload is not None:
        with open(cache_path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump(cache_payload, f)
    saved = (
        pace._PACE_HOURLY_CACHE_PATH,
        pace._now_unix,
        pace.request_refresh,
        pace._walk_pace_hourly,
    )
    pace._PACE_HOURLY_CACHE_PATH = cache_path
    pace._now_unix = lambda: now
    pace.request_refresh = spawn

    def inline_walk_forbidden(_win_start, _pool=None):
        raise AssertionError("render path walked transcripts inline")

    pace._walk_pace_hourly = inline_walk_forbidden
    return saved


def _restore_pace(saved):
    (
        pace._PACE_HOURLY_CACHE_PATH,
        pace._now_unix,
        pace.request_refresh,
        pace._walk_pace_hourly,
    ) = saved


def _check_pace_fresh_hit(failures):
    """A fresh cache entry is served with no spawn and no inline walk."""
    spawn = _SpawnRecorder()
    with tempfile.TemporaryDirectory() as tmp:
        payload = _pace_cache_entry(_WIN_START, _NOW - 5, [1.0, 2.0])
        saved = _pin_pace(tmp, _NOW, spawn, payload)
        try:
            result = pace._pace_hourly_cached(_WIN_START)
        finally:
            _restore_pace(saved)
    if result != [1.0, 2.0]:
        failures.append(f"fresh hit: expected [1.0, 2.0], got {result!r}")
    if spawn.calls:
        failures.append(f"fresh hit spawned a refresh: {spawn.calls!r}")


def _check_pace_stale_serves_and_spawns(failures):
    """A stale entry is still served, and a refresh is requested."""
    spawn = _SpawnRecorder()
    with tempfile.TemporaryDirectory() as tmp:
        payload = _pace_cache_entry(_WIN_START, _NOW - 60, [3.0, 4.0])
        saved = _pin_pace(tmp, _NOW, spawn, payload)
        try:
            result = pace._pace_hourly_cached(_WIN_START)
        finally:
            _restore_pace(saved)
    if result != [3.0, 4.0]:
        failures.append(f"stale serve: expected [3.0, 4.0], got {result!r}")
    if spawn.calls != [("pace-hourly", _WIN_START)]:
        failures.append(f"stale spawn calls: {spawn.calls!r}")


def _check_pace_miss_returns_empty_and_spawns(failures):
    """No entry for the window: honest no-data ([]) plus a refresh request.
    Covers the absent-file, unparseable, and wrong-shape cache cases."""
    for label, raw in (
        ("absent", None),
        ("corrupt", "not json"),
        ("non-dict-entries", '{"entries": [1]}'),
        # A v1-format or torn-write value (float where the v2 entry dict
        # belongs) must read as "no data", never crash the render.
        ("float-entry", f'{{"entries": {{"{int(_WIN_START)}": 5.0}}}}'),
    ):
        spawn = _SpawnRecorder()
        with tempfile.TemporaryDirectory() as tmp:
            saved = _pin_pace(tmp, _NOW, spawn)
            if raw is not None:
                with open(
                    pace._PACE_HOURLY_CACHE_PATH, "w", encoding=_TEXT_ENCODING
                ) as f:
                    f.write(raw)
            try:
                result = pace._pace_hourly_cached(_WIN_START)
            finally:
                _restore_pace(saved)
        if result != []:
            failures.append(f"{label} miss: expected [], got {result!r}")
        if spawn.calls != [("pace-hourly", _WIN_START)]:
            failures.append(f"{label} miss spawn calls: {spawn.calls!r}")


def _check_pace_refresh_writes_cache(failures):
    """refresh_pace_hourly_cache persists the walk result where the render's
    cached read can serve it, and prunes to the newest entries."""
    with tempfile.TemporaryDirectory() as tmp:
        cache_path = os.path.join(tmp, "pace-cache-v2.json")
        stale_entries = {
            str(1_000_000 + i): {"computed_at_unix": float(i), "hourly": [0.0]}
            for i in range(pace._PACE_CACHE_MAX_ENTRIES + 3)
        }
        with open(cache_path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump({"entries": stale_entries}, f)
        saved = (pace._PACE_HOURLY_CACHE_PATH, pace._now_unix, pace._walk_pace_hourly)
        pace._PACE_HOURLY_CACHE_PATH = cache_path
        pace._now_unix = lambda: _NOW
        pace._walk_pace_hourly = lambda _ws, _pool=None: [5.0, 6.0]
        try:
            returned = pace.refresh_pace_hourly_cache(_WIN_START)
            spawn = _SpawnRecorder()
            saved_spawn = pace.request_refresh
            pace.request_refresh = spawn
            served = pace._pace_hourly_cached(_WIN_START)
            pace.request_refresh = saved_spawn
            with open(cache_path, encoding=_TEXT_ENCODING) as f:
                entries = json.load(f)["entries"]
        finally:
            (
                pace._PACE_HOURLY_CACHE_PATH,
                pace._now_unix,
                pace._walk_pace_hourly,
            ) = saved
    if returned != [5.0, 6.0]:
        failures.append(f"refresh return: expected [5.0, 6.0], got {returned!r}")
    if served != [5.0, 6.0]:
        failures.append(f"refresh then read: expected [5.0, 6.0], got {served!r}")
    if spawn.calls:
        failures.append(f"fresh read after refresh spawned: {spawn.calls!r}")
    if len(entries) > pace._PACE_CACHE_MAX_ENTRIES:
        failures.append(f"prune kept {len(entries)} entries")
    if str(int(_WIN_START)) not in entries:
        failures.append("prune dropped the entry just written")


def _check_pace_refresh_write_error_suppressed(failures):
    """An unwritable cache path must not raise out of the refresher."""
    saved = (pace._PACE_HOURLY_CACHE_PATH, pace._now_unix, pace._walk_pace_hourly)
    with tempfile.TemporaryDirectory() as tmp:
        pace._PACE_HOURLY_CACHE_PATH = os.path.join(tmp, "missing-dir", "cache.json")
        pace._now_unix = lambda: _NOW
        pace._walk_pace_hourly = lambda _ws, _pool=None: [7.0]
        try:
            returned = pace.refresh_pace_hourly_cache(_WIN_START)
        finally:
            (
                pace._PACE_HOURLY_CACHE_PATH,
                pace._now_unix,
                pace._walk_pace_hourly,
            ) = saved
    if returned != [7.0]:
        failures.append(f"write-error refresh: expected [7.0], got {returned!r}")


class _SubcommandRecorder:
    """Stands in for walker._walker_subcommand; records each argv and answers
    with a canned reply. Never spawns a process."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.timeouts = []

    def __call__(self, subcommand, *args, timeout=2):
        self.calls.append((subcommand, *args))
        self.timeouts.append(timeout)
        return self.reply


def _pin_walk(roots, recorder, brain_roots=()):
    """Point pace's walk at fixed roots, a fixed brain-root list, a pinned
    clock and a recording subcommand fake. Returns the state to restore."""
    saved = (
        pace._walker_root_list,
        pace._walker_subcommand,
        pace.antigravity_brain_roots,
        pace._now_unix,
    )
    pace._walker_root_list = lambda: list(roots)
    pace._walker_subcommand = recorder
    pace.antigravity_brain_roots = lambda: list(brain_roots)
    pace._now_unix = lambda: _NOW
    return saved


def _restore_walk(saved):
    (
        pace._walker_root_list,
        pace._walker_subcommand,
        pace.antigravity_brain_roots,
        pace._now_unix,
    ) = saved


def _expected_argv(roots, pool=None):
    extra_flags = []
    for root in roots[1:]:
        extra_flags += ["--extra-projects-root", root]
    pool_flags = ["--pool", pool] if pool in ("gemini", "3p") else []
    return (
        "pace-hourly",
        "--win-start",
        repr(float(_WIN_START)),
        "--now",
        repr(_NOW),
        "--projects-root",
        roots[0],
        *extra_flags,
        "--no-config",
        *pool_flags,
    )


def _check_walk_builds_argv_and_returns_hourly(failures):
    """(a) Two roots and pool gemini: one subcommand call with the exact argv,
    and the reply's hourly list comes back."""
    roots = ["root-one", "root-two"]
    recorder = _SubcommandRecorder({"hourly": [1.0, 2.0], "buckets": 2})
    saved = _pin_walk(roots, recorder)
    try:
        result = pace._walk_pace_hourly(_WIN_START, "gemini")
    finally:
        _restore_walk(saved)
    if result != [1.0, 2.0]:
        failures.append(f"walk result: expected [1.0, 2.0], got {result!r}")
    if recorder.calls != [_expected_argv(roots, "gemini")]:
        failures.append(f"walk argv: {recorder.calls!r}")
    # The refresh runs on the server's pool, never on a render, so it gets the
    # background ceiling rather than the 2 s render cap.
    if recorder.timeouts != [30.0] or pace._BACKGROUND_WALK_TIMEOUT_SECONDS != 30.0:
        failures.append(f"walk timeout: {recorder.timeouts!r}")


def _check_walk_pool_flags(failures):
    """No pool and an unknown pool pass no --pool; 3p passes --pool 3p."""
    for pool in (None, "banana", "3p"):
        recorder = _SubcommandRecorder({"hourly": [0.0]})
        saved = _pin_walk(["root-one"], recorder)
        try:
            pace._walk_pace_hourly(_WIN_START, pool)
        finally:
            _restore_walk(saved)
        if recorder.calls != [_expected_argv(["root-one"], pool)]:
            failures.append(f"pool {pool!r} argv: {recorder.calls!r}")


def _check_walk_adds_brain_roots_under_a_pool(failures):
    """Under a quota pool the Antigravity brain directories reach the binary
    as extra roots (skipping one already in the root list); without a pool
    they stay out, so Claude's own needle never counts Antigravity spend."""
    roots = ["root-one", "root-two"]
    brains = ["brain-cli", "root-two"]
    recorder = _SubcommandRecorder({"hourly": [0.0]})
    saved = _pin_walk(roots, recorder, brains)
    try:
        pace._walk_pace_hourly(_WIN_START, "gemini")
        pace._walk_pace_hourly(_WIN_START)
    finally:
        _restore_walk(saved)
    expected = [
        _expected_argv(["root-one", "root-two", "brain-cli"], "gemini"),
        _expected_argv(roots),
    ]
    if recorder.calls != expected:
        failures.append(f"brain roots argv: {recorder.calls!r}")


def _check_walk_no_roots_never_calls(failures):
    """(c) No roots: the binary is never called and the series is []."""
    recorder = _SubcommandRecorder({"hourly": [9.0]})
    saved = _pin_walk([], recorder)
    try:
        result = pace._walk_pace_hourly(_WIN_START)
    finally:
        _restore_walk(saved)
    if result != [] or recorder.calls:
        failures.append(f"no roots: result {result!r}, calls {recorder.calls!r}")


def _check_walk_bad_replies_are_failures(failures):
    """(d) Anything but a list of numbers under "hourly" is a failed walk."""
    for reply in (
        None,
        [1.0],
        {},
        {"hourly": "x"},
        {"hourly": [1.0, "2"]},
        {"hourly": [True]},
    ):
        saved = _pin_walk(["root-one"], _SubcommandRecorder(reply))
        try:
            result = pace._walk_pace_hourly(_WIN_START)
        finally:
            _restore_walk(saved)
        if result is not None:
            failures.append(f"reply {reply!r}: expected None, got {result!r}")


def _check_failed_walk_keeps_cache(failures):
    """(b) A failed walk after a good entry exists writes nothing (the cache
    file is byte-identical) and returns the old series; with no entry it
    returns []."""
    with tempfile.TemporaryDirectory() as tmp:
        cache_path = os.path.join(tmp, "pace-cache-v2.json")
        with open(cache_path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump(_pace_cache_entry(_WIN_START, _NOW - 60, [3.0, 4.0]), f)
        with open(cache_path, "rb") as f:
            before = f.read()
        saved_path = pace._PACE_HOURLY_CACHE_PATH
        saved = _pin_walk(["root-one"], _SubcommandRecorder(None))
        pace._PACE_HOURLY_CACHE_PATH = cache_path
        try:
            kept = pace.refresh_pace_hourly_cache(_WIN_START)
            absent = pace.refresh_pace_hourly_cache((_WIN_START + 3600, "gemini"))
        finally:
            _restore_walk(saved)
            pace._PACE_HOURLY_CACHE_PATH = saved_path
        with open(cache_path, "rb") as f:
            after = f.read()
    if kept != [3.0, 4.0]:
        failures.append(f"failed walk: expected old series, got {kept!r}")
    if absent != []:
        failures.append(f"failed walk without entry: expected [], got {absent!r}")
    if after != before:
        failures.append("failed walk rewrote the cache file")


def main():
    failures = []
    _check_pace_fresh_hit(failures)
    _check_pace_stale_serves_and_spawns(failures)
    _check_pace_miss_returns_empty_and_spawns(failures)
    _check_pace_refresh_writes_cache(failures)
    _check_pace_refresh_write_error_suppressed(failures)
    _check_walk_builds_argv_and_returns_hourly(failures)
    _check_walk_pool_flags(failures)
    _check_walk_adds_brain_roots_under_a_pool(failures)
    _check_walk_no_roots_never_calls(failures)
    _check_walk_bad_replies_are_failures(failures)
    _check_failed_walk_keeps_cache(failures)

    if failures:
        for f in failures:
            print(f"FAIL: {f}")
        sys.exit(1)
    print(
        "OK: pace hourly cache is stale-while-revalidate - no inline walks,"
        " stale entries served, misses degrade honestly, refresher persists"
        " and prunes"
    )


if __name__ == "__main__":
    main()

"""Generic TTL disk-cache mechanics shared by every single-value, per-key
on-disk cache in this package (currently: statusline.py's git-ref cache and
beacon_cache.py's beacons-latest cache).

Each caller owns its own cache-key -> path mapping and its own payload shape;
this module only owns the two things that were duplicated verbatim between
them: the read-with-TTL-check and the atomic (tmp + os.replace) write, both
of which must never raise -- a cache miss, a corrupt file, or an unwritable
directory all degrade to "recompute this render", never to a crash.

Not a fit for every disk cache in the package: beacon.py's bias-factor cache
and pace.py/burnrate.py's hourly/window-spend caches hold MULTIPLE keyed
entries in one file (so a single TTL check per file doesn't apply), and the
bias cache additionally varies its own TTL per entry (failure vs success).
Forcing those into this single-value contract would need a validation-
predicate parameter no other caller wants -- left as their own copies.
"""

import json
import os
import threading
import time
from collections import OrderedDict

_CACHE_TIMESTAMP_KEY = "cached_at_unix"

# Refreshes that found nothing new, held in memory instead of on disk:
# path -> (the file's contents at that moment, the newly stamped payload).
# Bounded so a long-lived server cannot grow one entry per path forever.
_MAX_CONFIRMED_ENTRIES = 256
_confirmed: OrderedDict = OrderedDict()
_confirmed_lock = threading.Lock()


def read_ttl_cache(path, ttl_seconds):
    """Return the cached payload dict at `path` (including its internal
    timestamp key) if it exists, parses as a dict, and is within
    `ttl_seconds`; otherwise None. A missing file, corrupt/partial JSON, or
    a non-dict payload are all treated as "no cache" -- never raises."""
    cached = read_raw_cache(path)
    if cached is None:
        return None
    if time.time() - cached.get(_CACHE_TIMESTAMP_KEY, 0) >= ttl_seconds:
        return None
    return cached


def read_raw_cache(path):
    """Return the cached payload dict at `path` regardless of its TTL age, or
    None if the file is missing, corrupt/partial JSON, or not a dict.

    Pairs with write_ttl_cache for stale-while-revalidate callers (git-ref,
    beacons-latest) that need to serve a stale entry immediately while
    handing recomputation to the resident server's worker pool, rather than
    blocking the render on a synchronous recompute -- read_ttl_cache's
    fresh-or-None contract discards exactly the stale value those callers
    need to serve.

    A refresh_ttl_cache call that left the file alone is applied here, for as
    long as the file still holds what it was compared against.
    """
    cached = _load(path)
    with _confirmed_lock:
        entry = _confirmed.get(path)
    if entry is not None and entry[0] == cached:
        return dict(entry[1])
    return cached


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
    except (OSError, ValueError):
        return None
    return cached if isinstance(cached, dict) else None


def without_timestamp(payload):
    return {k: v for k, v in payload.items() if k != _CACHE_TIMESTAMP_KEY}


def refresh_ttl_cache(path, payload, identity=without_timestamp):
    """write_ttl_cache for a periodic refresh by the process that also reads
    the entry: when the file already says the same thing, keep the new stamp
    (and whatever fields `identity` ignores) in memory and create no file.

    `identity` maps a payload, stored or new, to the part whose change is
    worth a write; it must leave out the timestamp. Another process, or this
    one after a restart, sees the older stamp and simply refreshes once."""
    stored = _load(path)
    if stored is None or identity(stored) != identity(payload):
        with _confirmed_lock:
            _confirmed.pop(path, None)
        write_ttl_cache(path, payload)
        return
    with _confirmed_lock:
        _confirmed[path] = (stored, {**payload, _CACHE_TIMESTAMP_KEY: time.time()})
        _confirmed.move_to_end(path)
        if len(_confirmed) > _MAX_CONFIRMED_ENTRIES:
            _confirmed.popitem(last=False)


def write_ttl_cache(path, payload):
    """Atomically write `payload` (stamped with the current time) to `path`
    via a pid-scoped tmp file + os.replace, so concurrent writers to the same
    path never see a partial file. Best-effort: a write failure (full disk,
    unwritable dir) is swallowed -- it costs the next read a recompute, never
    breaks the render that just computed `payload`."""
    stamped = {**payload, _CACHE_TIMESTAMP_KEY: time.time()}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(stamped, f)
        os.replace(tmp, path)
    except OSError:
        # Best-effort cache write; a failed write must not break rendering,
        # just cost the next read a recompute.
        pass

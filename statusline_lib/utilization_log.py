"""Append-only log of raw quota utilization samples.

The statusline payload's `rate_limits` object carries the live utilization
percentage for each rate-limit window, and it is otherwise discarded after
rendering. This module records it so later estimator comparisons can be scored
against the real quota instead of a transcript-dollar stand-in.

Each window is due once per clock hour and whenever its reset time changes.
Throttling is best effort: overlapping writers can read the same state and
append duplicate samples. The throttle check never reads the log itself.
Each batch starts on a new line in a single append-mode write. Readers skip
blank lines and malformed lines left by short writes. A short write does not
advance throttle state. Failures are reported to the shared error log when
possible and never reach the render.

The render calls capture_utilization_samples, which does no file I/O on the
resident server's receive loop in normal operation (the one exception is
reporting an unexpected capture failure to the error log): it parks the newest snapshot in one pending
slot (a newer snapshot replaces an unprocessed older one, so idle renders
cannot build a backlog) and asks the server's worker pool for the
"utilization-log" job, which drains the slot. A process with no pool (a plain
render) logs inline, since it has no receive loop to stall. A sample still
pending when the server exits may be dropped; capture is best effort. A render
with no sampleable window never touches the slot.

Imports:
  base        -- app_dir, hostname, log_traceback
  prefs       -- pref_bool, the on/off switch
  server_jobs -- has_refresh_sink, request_refresh (the worker pool hand-off)
"""

import itertools
import json
import math
import os
import threading
from datetime import datetime, timezone

from .base import app_dir, hostname, log_traceback
from .prefs import pref_bool
from .server_jobs import has_refresh_sink, request_refresh

PREFERENCE_NAME = "STATUSLINE_UTILIZATION_LOG"
LOG_FILE_NAME = ".statusline-utilization-samples.jsonl"
STATE_FILE_NAME = ".statusline-utilization-state.json"
ERROR_LOG_FILE_NAME = ".statusline-error.log"
_SECONDS_PER_HOUR = 3600


def _reject_constant(name):
    raise ValueError(f"non-JSON constant {name}")


def _is_valid_entry(entry):
    """The exact shape _log_samples writes: an int hour bucket and a reset
    that is a finite number, a string or null."""
    if not isinstance(entry, dict):
        return False
    hour = entry.get("hour")
    if isinstance(hour, bool) or not isinstance(hour, int):
        return False
    reset = entry.get("resets_at")
    return reset is None or _is_number(reset) or isinstance(reset, str)


def _read_state(state_path):
    """The per-window throttle state. An absent, torn, foreign or non-strict
    file (Infinity/NaN tokens, nesting too deep) reads as {} ("nothing
    written yet", which only costs one extra sample); an entry that is not
    the exact shape the writer produces is dropped on its own, and each kept
    entry is rebuilt from its two validated fields (nothing else is carried
    over), so everything _write_state receives is built from validated scalars
    and the next successful append rewrites clean state."""
    try:
        with open(state_path, encoding="utf-8") as f:
            windows = json.load(f, parse_constant=_reject_constant)["windows"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {}
    if not isinstance(windows, dict):
        return {}
    return {
        name: {"hour": entry["hour"], "resets_at": entry.get("resets_at")}
        for name, entry in windows.items()
        if isinstance(name, str) and _is_valid_entry(entry)
    }


def _write_state(state_path, windows):
    """Atomically replace the state file (pid-scoped temp file + os.replace)."""
    temporary_path = f"{state_path}.{os.getpid()}.tmp"
    with open(temporary_path, "w", encoding="utf-8") as f:
        json.dump({"windows": windows}, f, allow_nan=False)
    os.replace(temporary_path, state_path)


def _append_line(log_path, line):
    """Append a batch with one write, rejecting an incomplete append."""
    descriptor = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        payload = ("\n" + line).encode("utf-8")
        if os.write(descriptor, payload) != len(payload):
            raise OSError("incomplete append to utilization sample log")
    finally:
        os.close(descriptor)


def _is_number(value):
    """A finite int or float; bool is excluded. An int is finite by
    construction and is never converted to float (a huge one would overflow);
    only a float can be inf or nan, which JSON cannot carry."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _clean_reset(value):
    """The reset time as it is logged and throttled on: a finite number or a
    string as received, null for anything else (missing, bool, non-finite,
    containers), so the encoder and the state file never see it."""
    if _is_number(value) or isinstance(value, str):
        return value
    return None


def _is_due(window_state, hour_bucket, resets_at):
    """True when this window has no record for this hour, or its reset time
    moved (a new window started, so its first reading is always kept)."""
    if not isinstance(window_state, dict):
        return True
    return (
        window_state.get("hour") != hour_bucket
        or window_state.get("resets_at") != resets_at
    )


def _sample_line(window, window_data, now, host):
    sampled_at = datetime.fromtimestamp(now, tz=timezone.utc)
    return (
        json.dumps(
            {
                "sampled_at_unix": now,
                "sampled_at": sampled_at.isoformat(),
                "host": host,
                "window": window,
                "used_percentage": window_data["used_percentage"],
                "resets_at": _clean_reset(window_data.get("resets_at")),
            },
            allow_nan=False,
        )
        + "\n"
    )


def _sampleable_windows(rate_limits):
    """The (window, data) pairs the logger can sample: window dicts with a
    numeric used_percentage."""
    for window, window_data in rate_limits.items():
        if isinstance(window_data, dict) and _is_number(
            window_data.get("used_percentage")
        ):
            yield window, window_data


def _log_samples(rate_limits, now, directory):
    hour_bucket = int(now // _SECONDS_PER_HOUR)
    state_path = os.path.join(directory, STATE_FILE_NAME)
    windows = _read_state(state_path)
    host = hostname()
    lines = []
    for window, window_data in _sampleable_windows(rate_limits):
        try:
            resets_at = _clean_reset(window_data.get("resets_at"))
            if not _is_due(windows.get(window), hour_bucket, resets_at):
                continue
            line = _sample_line(window, window_data, now, host)
        except Exception:
            log_traceback(os.path.join(directory, ERROR_LOG_FILE_NAME))
            continue
        lines.append(line)
        windows[window] = {"hour": hour_bucket, "resets_at": resets_at}
    if not lines:
        return
    os.makedirs(directory, exist_ok=True)
    _append_line(os.path.join(directory, LOG_FILE_NAME), "".join(lines))
    _write_state(state_path, windows)


def log_utilization_samples(rate_limits, now, directory=None):
    """Record due windows using the caller's render time in Unix seconds."""
    directory = directory or app_dir()
    try:
        if not pref_bool(PREFERENCE_NAME, default=True):
            return
        if not isinstance(rate_limits, dict):
            return
        _log_samples(rate_limits, now, directory)
    except Exception:
        log_traceback(os.path.join(directory, ERROR_LOG_FILE_NAME))


_PENDING_LOCK = threading.Lock()
_PENDING_SNAPSHOT = None
_JOB_ACTIVE = False
_JOB_COUNTER = itertools.count()
JOB_KIND = "utilization-log"


def capture_utilization_samples(rate_limits, now, directory=None):
    """Queue the render's snapshot for logging without doing file I/O on the
    caller's thread when a worker pool exists. `now` is the render clock.

    Only a snapshot with a sampleable window touches the slot. One flag,
    flipped under the same lock as the slot, says whether a job is still going
    to read it: the worker clears the flag in the same hold in which it sees
    the slot empty, so a snapshot parked while the flag is set is always read,
    and one parked after it is cleared starts a fresh job. Each job has its own
    pool key, so the pool never refuses it because the previous job has not
    yet released its claim."""
    try:
        _capture(rate_limits, now, directory)
    except Exception:
        # Should never happen; reporting it is file I/O on the render loop,
        # accepted for this path only.
        log_traceback(os.path.join(directory or app_dir(), ERROR_LOG_FILE_NAME))


def _capture(rate_limits, now, directory):
    global _PENDING_SNAPSHOT, _JOB_ACTIVE
    if not has_refresh_sink():
        log_utilization_samples(rate_limits, now, directory)
        return
    if not isinstance(rate_limits, dict) or not any(
        True for _ in _sampleable_windows(rate_limits)
    ):
        return
    with _PENDING_LOCK:
        _PENDING_SNAPSHOT = (rate_limits, now, directory)
        if _JOB_ACTIVE:
            return
        _JOB_ACTIVE = True
        job_number = next(_JOB_COUNTER)
    submitted = False
    try:
        submitted = request_refresh(JOB_KIND, str(job_number))
    finally:
        if not submitted:
            with _PENDING_LOCK:
                _JOB_ACTIVE = False


def refresh_utilization_log(argument):
    """Worker-pool job for server_jobs' "utilization-log" kind: log the
    pending snapshot, repeating while a newer one was parked meanwhile, and
    clear the active flag in the hold that finds the slot empty. `argument`
    only gives this job its own pool key."""
    global _PENDING_SNAPSHOT, _JOB_ACTIVE
    del argument
    try:
        while True:
            with _PENDING_LOCK:
                snapshot = _PENDING_SNAPSHOT
                _PENDING_SNAPSHOT = None
                if snapshot is None:
                    _JOB_ACTIVE = False
                    return
            log_utilization_samples(*snapshot)
    except BaseException:
        with _PENDING_LOCK:
            _JOB_ACTIVE = False
        raise

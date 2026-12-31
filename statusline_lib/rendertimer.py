"""Render-duration instrumentation for the Python harness renders, mirroring
the Pi extension's footer timer (``pi-extension/renderer.ts``,
``installStatuslineFooter``, commit 0323dbc).

The resident server measures each request and appends that duration to the
NEXT render's footer: ``format_render_suffix`` reads the PRIOR render's
duration plus this session's peak (call it before rendering), and
``record_render`` remembers the request just handled.

The figures live in this process's memory. Only the server that measured them
reads them and they change on every render, so a file would be one write per
render for nothing. A server restart starts the peak over.

Peak tracking is per-session by construction: each (state directory, session
id) pair gets its own entry, so a new session id inherits no peak. A harness
with no session id in its payload (Qwen) collapses onto one shared entry.
"""

import os
from collections import OrderedDict

from .base import RESET, sanitize_state_key
from .base import state_dir as _resolve_state_dir
from .prefs import pref_bool

# Same env var name and default-on/"0"-disables semantics as the Pi footer.
RENDER_TIMING_ENV_VAR = "STATUSLINE_RENDER_TIMING"

# 256-color grey -- matches Pi's DIM (`\x1b[38;5;245m`) and statusline.py's
# existing muted-label color, so the suffix reads as secondary text.
_DIM = "\x1b[38;5;245m"

_SHARED_KEY = "shared"

# (state directory, session) -> (last_ms, peak_ms), bounded for a server that
# outlives many sessions.
_MAX_TIMED_SESSIONS = 256
_timings: OrderedDict = OrderedDict()


def timing_enabled():
    """The one authoritative gate, shared by the suffix and the write, so a
    live re-enable cannot leave a formatter reading timing nothing records
    any more. Resolved like every other STATUSLINE_* setting (prefs file >
    env > default on) instead of from the inherited environment alone: the
    harness process picks its env up once at launch, and the resident server
    that does both the formatting and the recording outlives that launch."""
    return pref_bool(RENDER_TIMING_ENV_VAR, default=True)


def _sanitize(session_id):
    """Thin wrapper around the shared sanitizer: empty/absent ids collapse
    onto one shared key (Qwen's payload carries no session id at all)."""
    return sanitize_state_key(session_id) or _SHARED_KEY


def _timer_key(session_id, state_dir):
    return (os.fspath(_resolve_state_dir(state_dir)), _sanitize(session_id))


def read_previous(session_id=None, state_dir=None):
    """Return ``(last_ms, peak_ms)`` from the previous render, or None on the
    first one."""
    return _timings.get(_timer_key(session_id, state_dir))


def record_render(elapsed_ms, session_id=None, state_dir=None):
    """Remember this render's duration and the updated session peak. Must
    never raise: a bad ``elapsed_ms`` costs the NEXT render's timing suffix,
    never the render."""
    if not timing_enabled():
        return
    try:
        elapsed_ms = float(elapsed_ms)
    except (TypeError, ValueError):
        return
    key = _timer_key(session_id, state_dir)
    previous = _timings.get(key)
    peak_ms = max(elapsed_ms, previous[1] if previous else 0.0)
    _timings[key] = (elapsed_ms, peak_ms)
    _timings.move_to_end(key)
    while len(_timings) > _MAX_TIMED_SESSIONS:
        _timings.popitem(last=False)


def format_render_suffix(session_id=None, state_dir=None):
    """Return the dim `ui <dur> peak <dur>` suffix for the previous render
    (Pi's exact wording, see renderer.ts line3), or "" when disabled or no
    prior render exists yet."""
    if not timing_enabled():
        return ""
    previous = read_previous(session_id, state_dir)
    if previous is None:
        return ""
    last_ms, peak_ms = previous
    return f"{_DIM}ui {last_ms:.2f}ms peak {peak_ms:.2f}ms{RESET}"

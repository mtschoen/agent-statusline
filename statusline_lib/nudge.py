"""Wrap nudge: the shared state-file contract between the statusline (producer)
and the prompt/invocation hook (consumer).

Only the statusline's stdin payload carries live context-window occupancy
(``context_window.current_usage``); a hook's payload may not (though Antigravity
brain transcripts also record per-step prompt tokens as a fallback). So the
statusline records occupancy in a per-session state file whenever it changes,
and the nudge hook reads that file.

Two stages fire at most once each per session:
  * 250K tokens ("250k") -- context-hygiene caution line; start looking for a
    natural stopping point to wrap or chain before ~300K.
  * 300K tokens ("300k") -- soft-ceiling escalation if the session kept running
    past the 250K reminder.

State lives under ``state_dir()`` (``~/.claude/state`` or
``~/.gemini/antigravity-cli/state``, overridable with ``CLAUDE_STATE_DIR``).
"""

import json
import os

from .base import sanitize_state_key
from .base import state_dir as _resolve_state_dir

_TEXT_ENCODING = "utf-8"

# Context-hygiene caution line; also the statusline yellow anchor on 1M models.
NUDGE_THRESHOLD_TOKENS = 250_000

# Soft ceiling the nudge text points at; past here a follow-up nudge fires once.
NUDGE_SOFT_CEILING_TOKENS = 300_000


def format_nudge(ctx_used, stage=None):
    """Build the wrap-nudge system message for either the 250K or 300K stage.
    Reports live occupancy so the agent can act on the signal concretely."""
    used_k = round((ctx_used or 0) / 1000)
    ceiling_k = NUDGE_SOFT_CEILING_TOKENS // 1000
    over_ceiling = stage == "300k" or (ctx_used or 0) >= NUDGE_SOFT_CEILING_TOKENS
    if over_ceiling:
        lead = (
            f"This session is around {used_k}K tokens of context, past the "
            f"~{ceiling_k}K soft ceiling where model recall degrades and every "
            "turn re-reads a large prefix."
        )
    else:
        lead = (
            f"This session is around {used_k}K tokens of context. Model recall "
            "degrades as the window fills, and every turn re-reads the full "
            f"context, so past ~{ceiling_k}K it is usually worth winding down."
        )
    return (
        f"{lead} This is a soft signal: do not interrupt in-progress work. "
        "Once the current ask or plan task reaches a natural stopping point, "
        "run the wrap skill in chain mode: wrap with a handoff and continue "
        "in a fresh background session. If work genuinely needs to keep going "
        "long, keep going; there is no hard ceiling. Skip this if a wrap or "
        "chain already happened or the owner declined this session."
    )


def ctx_state_path(session_id, state_dir=None):
    return os.path.join(
        _resolve_state_dir(state_dir), f"ctx-{sanitize_state_key(session_id)}.json"
    )


def marker_path(session_id, state_dir=None):
    return os.path.join(
        _resolve_state_dir(state_dir), f"wrap-nudge-{sanitize_state_key(session_id)}"
    )


def write_ctx_state(session_id, ctx_used, window_size, now, state_dir=None):
    """Persist live context occupancy for ``session_id``. Best-effort: a
    state-dir failure degrades the nudge, never the statusline render.

    Unchanged occupancy is not rewritten, so ``ts`` is when the value was
    first seen."""
    if not session_id:
        return
    path = ctx_state_path(session_id, state_dir)
    payload = {"ctx_used": int(ctx_used), "window_size": int(window_size), "ts": now}
    if _holds_occupancy(path, payload):
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary_path = f"{path}.tmp"
        with open(temporary_path, "w", encoding=_TEXT_ENCODING) as handle:
            json.dump(payload, handle)
        os.replace(temporary_path, path)
    except OSError:
        # Non-essential side channel; never fail the statusline render on disk errors.
        pass


def _holds_occupancy(path, payload):
    try:
        with open(path, encoding=_TEXT_ENCODING) as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return False
    if not isinstance(stored, dict):
        return False
    return all(stored.get(k) == payload[k] for k in ("ctx_used", "window_size"))


def _parse_ctx_state(session_id, state_dir=None):
    if not session_id:
        return None, None
    path = ctx_state_path(session_id, state_dir)
    try:
        with open(path, encoding=_TEXT_ENCODING) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    value = data.get("ctx_used")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, None
    raw_ts = data.get("ts")
    ts = (
        float(raw_ts)
        if not isinstance(raw_ts, bool) and isinstance(raw_ts, (int, float))
        else None
    )
    return int(value), ts


def read_ctx_used(session_id, state_dir=None):
    """Return the last-written ``ctx_used`` for ``session_id``, or None when the
    file is absent or unreadable."""
    used, _ = _parse_ctx_state(session_id, state_dir)
    return used


def read_ctx_sample(session_id, state_dir=None):
    """Return ``(ctx_used, ts)`` when ``session_id`` has a positive occupancy
    sample on disk, or None when absent, unreadable, or non-positive."""
    used, ts = _parse_ctx_state(session_id, state_dir)
    if used is None or used <= 0:
        return None
    return used, ts


def select_newest_ctx_used(state_sample, transcript_sample):
    """Choose the newer usable ``(ctx_used, ts)`` sample, even when occupancy
    dropped after compaction."""
    if state_sample is None:
        return transcript_sample[0] if transcript_sample is not None else None
    if transcript_sample is None:
        return state_sample[0]
    state_used, state_ts = state_sample
    transcript_used, transcript_ts = transcript_sample
    if state_ts is not None and transcript_ts is not None:
        return transcript_used if transcript_ts > state_ts else state_used
    return transcript_used if transcript_ts is not None else state_used


def read_marker(session_id, state_dir=None):
    """Return the recorded nudge stage ('250k', '300k', or legacy 'fired'), or
    None when no marker file exists yet."""
    path = marker_path(session_id, state_dir)
    try:
        with open(path, encoding=_TEXT_ENCODING) as handle:
            content = handle.read().strip().lower()
    except OSError:
        return None
    return content or "fired"


def nudge_stage(ctx_used, session_id, state_dir=None, threshold=NUDGE_THRESHOLD_TOKENS):
    """Return the stage to fire ('250k' or '300k'), or None to stay silent."""
    if ctx_used is None or ctx_used < threshold:
        return None
    existing = read_marker(session_id, state_dir)
    if existing in ("300k", "fired"):
        return None
    if ctx_used >= NUDGE_SOFT_CEILING_TOKENS and threshold <= NUDGE_SOFT_CEILING_TOKENS:
        return "300k"
    if existing == "250k":
        return None
    return "250k"


def should_nudge(
    ctx_used, session_id, state_dir=None, threshold=NUDGE_THRESHOLD_TOKENS
):
    """True iff occupancy crosses an unfired nudge stage (250K, then 300K)."""
    return (
        nudge_stage(ctx_used, session_id, state_dir=state_dir, threshold=threshold)
        is not None
    )


def write_marker(session_id, state_dir=None, stage="250k"):
    """Record the highest stage fired for ``session_id`` ('250k' or '300k')."""
    path = marker_path(session_id, state_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding=_TEXT_ENCODING) as handle:
            handle.write(f"{stage}\n")
    except OSError:
        # Non-essential side channel; never fail the statusline render on disk errors.
        pass

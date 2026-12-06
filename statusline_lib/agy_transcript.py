"""Antigravity CLI ('agy') brain transcript helpers.

Antigravity writes per-session JSONL transcripts under
`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl`
(though `payload['transcript_path']` in agy <=1.5.22 omits `-cli` and points at
`~/.gemini/antigravity/brain/...`). Each planner call appends a
`PLANNER_RESPONSE` line carrying `created_at`, `model`, `input_tokens`,
`cache_read_tokens`, `output_tokens`, and optional `content`, and each user
prompt appends a `USER_INPUT` line with `source == "USER_EXPLICIT"`.

Normalizing `PLANNER_RESPONSE` into the same `{"timestamp", "message"}` shape
Claude Code uses lets `cost.py` share one accumulation and deduplication
pipeline across both harnesses.
"""

import os
from datetime import datetime

from .base import _json_loads

_TAIL_READ_BYTES = 65_536
_MAX_TAIL_SCAN_BYTES = 4 * 1024 * 1024


def antigravity_brain_transcript(session_id):
    """Return the existing Antigravity brain transcript path for `session_id`,
    or None when `session_id` is empty or has no brain transcript on disk."""
    if not session_id:
        return None
    candidate = os.path.join(
        os.path.expanduser("~"),
        ".gemini",
        "antigravity-cli",
        "brain",
        str(session_id),
        ".system_generated",
        "logs",
        "transcript.jsonl",
    )
    return candidate if os.path.isfile(candidate) else None


def antigravity_brain_roots():
    """Existing Antigravity brain directories, realpath-canonical: the CLI's
    `~/.gemini/antigravity-cli/brain` first, then `~/.gemini/antigravity/brain`
    (where agy <=1.5.22 pointed). Each `<id>/` under one holds a transcript
    agent-walker discovers when the directory is passed as a projects root."""
    gemini_dir = os.path.join(os.path.expanduser("~"), ".gemini")
    candidates = (
        os.path.join(gemini_dir, "antigravity-cli", "brain"),
        os.path.join(gemini_dir, "antigravity", "brain"),
    )
    return [os.path.realpath(path) for path in candidates if os.path.isdir(path)]


def resolve_agy_transcript_path(raw_path, session_id=""):
    """Resolve an Antigravity transcript path, repairing the missing `-cli`
    segment in `payload['transcript_path']` when the repaired file exists."""
    if raw_path and os.path.isfile(raw_path):
        return raw_path
    by_session = antigravity_brain_transcript(session_id)
    if by_session:
        return by_session
    if not raw_path or not isinstance(raw_path, str):
        return None
    for wrong_segment, right_segment in (
        (
            os.path.join(".gemini", "antigravity", "brain"),
            os.path.join(".gemini", "antigravity-cli", "brain"),
        ),
        (".gemini/antigravity/brain", ".gemini/antigravity-cli/brain"),
    ):
        if wrong_segment in raw_path:
            repaired = raw_path.replace(wrong_segment, right_segment, 1)
            if os.path.isfile(repaired):
                return repaired
    return None


def normalize_agy_assistant_entry(entry):
    """Convert an Antigravity `PLANNER_RESPONSE` dict into the Claude assistant
    entry shape `cost.py` consumes."""
    step_index = entry.get("step_index")
    message_id = f"agy-step:{step_index}" if step_index is not None else None
    usage = {
        "input_tokens": int(entry.get("input_tokens") or 0),
        "cache_read_input_tokens": int(entry.get("cache_read_tokens") or 0),
        "cache_creation_input_tokens": int(entry.get("cache_creation_tokens") or 0),
        "output_tokens": int(entry.get("output_tokens") or 0),
    }
    return {
        "timestamp": entry.get("created_at"),
        "message": {
            "role": "assistant",
            "id": message_id,
            "model": entry.get("model") or "",
            "usage": usage,
        },
    }


def extract_agy_model_selection(entry):
    """Return the previous and selected models from an Antigravity settings notice."""
    content = entry.get("content")
    if (
        entry.get("type") != "USER_INPUT"
        or not isinstance(content, str)
        or "<USER_SETTINGS_CHANGE>" not in content
    ):
        return None
    notice = "The user changed setting `Model Selection` from "
    _, _, change = content.partition(notice)
    previous, _, target = change.partition(" to ")
    target = target.partition("\n")[0].partition(". ")[0].strip().removesuffix(".")
    return (previous.strip(), target) if target and target != "None" else None


def is_agy_user_prompt(entry):
    """True when `entry` is a typed user prompt in an Antigravity transcript."""
    if entry.get("type") != "USER_INPUT":
        return False
    source = entry.get("source")
    if source not in (None, "", "USER_EXPLICIT"):
        return False
    return bool(str(entry.get("content") or "").strip())


def entry_timestamp_seconds(entry):
    """Parse `timestamp` (Claude) or `created_at` (Antigravity) to Unix seconds."""
    raw_timestamp = entry.get("timestamp") or entry.get("created_at")
    if not raw_timestamp or not isinstance(raw_timestamp, str):
        return None
    try:
        return datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _planner_sample_from_line(raw_line):
    if b"PLANNER_RESPONSE" not in raw_line:
        return None
    try:
        entry = _json_loads(raw_line.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return None
    if not isinstance(entry, dict) or entry.get("type") != "PLANNER_RESPONSE":
        return None
    used = (
        int(entry.get("input_tokens") or 0)
        + int(entry.get("cache_read_tokens") or 0)
        + int(entry.get("cache_creation_tokens") or 0)
    )
    if used <= 0:
        return None
    return used, entry_timestamp_seconds(entry)


def read_tail_ctx_sample(
    raw_path,
    session_id="",
    tail_bytes=_TAIL_READ_BYTES,
    max_bytes=_MAX_TAIL_SCAN_BYTES,
):
    """Read ``(ctx_used, created_at_unix)`` from the latest usable
    ``PLANNER_RESPONSE`` near the tail of an Antigravity brain transcript,
    extending backward across chunk boundaries up to ``max_bytes``."""
    resolved = resolve_agy_transcript_path(raw_path, session_id)
    if not resolved:
        return None
    try:
        size = os.path.getsize(resolved)
        with open(resolved, "rb") as handle:
            position = size
            scanned = 0
            carry = b""
            while position > 0 and scanned < max_bytes:
                step = min(tail_bytes, position, max_bytes - scanned)
                position -= step
                scanned += step
                handle.seek(position)
                parts = (handle.read(step) + carry).split(b"\n")
                if position > 0:
                    carry = parts[0]
                    complete_lines = parts[1:]
                else:
                    complete_lines = parts
                for raw_line in reversed(complete_lines):
                    sample = _planner_sample_from_line(raw_line)
                    if sample is not None:
                        return sample
    except OSError:
        return None
    return None


def read_tail_ctx_used(
    raw_path,
    session_id="",
    tail_bytes=_TAIL_READ_BYTES,
    max_bytes=_MAX_TAIL_SCAN_BYTES,
):
    """Read the latest ``PLANNER_RESPONSE`` prompt token occupancy from the tail
    of an Antigravity brain transcript, or None when unavailable."""
    sample = read_tail_ctx_sample(
        raw_path, session_id=session_id, tail_bytes=tail_bytes, max_bytes=max_bytes
    )
    return sample[0] if sample is not None else None

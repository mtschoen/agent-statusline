"""Transcript discovery and line parsing that serve the burn-rate window sum."""

import os
from datetime import datetime

from .agy_transcript import normalize_agy_assistant_entry
from .base import _json_loads


def _parse_pace_line(line, seen_ids, earliest):
    """Parse one JSONL line for the spend walk. Returns (ts, usage, model_id),
    or None to skip (blank, malformed, non-assistant, duplicate id, too old)."""
    if not line.strip():
        return None
    try:
        e = _json_loads(line)
    except Exception:
        return None
    if not isinstance(e, dict):
        return None
    if e.get("type") == "PLANNER_RESPONSE":
        e = normalize_agy_assistant_entry(e)
    msg = e.get("message") or {}
    if msg.get("role") != "assistant":
        return None
    mid = msg.get("id")
    if mid and mid in seen_ids:
        return None
    ts_str = e.get("timestamp")
    if not ts_str:
        return None
    try:
        ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None
    if ts < earliest:
        return None
    # Only mark the id as seen once the line fully validates -- a truncated
    # line (e.g. missing timestamp) must not poison the id, or the later
    # complete copy of the same message gets dropped as a false duplicate.
    if mid:
        seen_ids.add(mid)
    return ts, (msg.get("usage") or {}), (msg.get("model") or "")


def _scandir_entries(dir_path):
    """os.scandir as a list; [] when the directory is missing or unreadable
    (a session dir without a subagents/ child is the everyday case)."""
    try:
        with os.scandir(dir_path) as it:
            return list(it)
    except OSError:
        return []


def _entry_in_window(entry, earliest):
    """True when the DirEntry's mtime is at/after `earliest`; unreadable -> False."""
    try:
        return entry.stat().st_mtime >= earliest
    except OSError:
        return False


def _discover_pace_groups(roots, earliest):
    """Group transcript files (parent jsonl + its subagents) by
    (slug, session_id), keeping only files whose mtime could hold in-range
    entries. The mtime prefilter prunes ~80% of files.

    Built on os.scandir rather than glob + os.path.getmtime: DirEntry.stat()
    reuses the directory listing's attributes (no per-file stat syscall on
    Windows, one round-trip per directory on network shares), where per-file
    getmtime cost seconds per render once roots grew to thousands of files.
    """
    groups = {}
    for proj_root in roots:
        for slug_entry in _scandir_entries(proj_root):
            if slug_entry.is_dir(follow_symlinks=False):
                _collect_session_files(slug_entry, earliest, groups)
    return groups


def _collect_session_files(slug_entry, earliest, groups):
    """One slug dir's contribution to the pace groups: parent JSONLs directly
    under the slug dir, Antigravity's `.system_generated/logs/transcript.jsonl`
    when `slug_entry` is an Antigravity brain dir, plus each session dir's
    subagent JSONLs."""
    slug = slug_entry.name
    for entry in _scandir_entries(slug_entry.path):
        if entry.name.endswith(".jsonl"):
            if _entry_in_window(entry, earliest):
                session_id = entry.name[: -len(".jsonl")]
                groups.setdefault((slug, session_id), []).append(entry.path)
        elif entry.name == ".system_generated" and entry.is_dir(follow_symlinks=False):
            _collect_agy_brain_transcript(entry.path, slug, earliest, groups)
        elif entry.is_dir(follow_symlinks=False):
            _collect_subagent_files(entry, slug, earliest, groups)


def _collect_agy_brain_transcript(system_generated_path, session_id, earliest, groups):
    """`<session_id>/.system_generated/logs/transcript.jsonl` under Antigravity's
    brain root, reusing DirEntry.stat() for the mtime window filter."""
    for sub in _scandir_entries(os.path.join(system_generated_path, "logs")):
        if sub.name == "transcript.jsonl" and _entry_in_window(sub, earliest):
            groups.setdefault(("antigravity", session_id), []).append(sub.path)


def _collect_subagent_files(session_entry, slug, earliest, groups):
    """agent-*.jsonl under `<session dir>/subagents`, grouped with the parent
    session's (slug, session_id) key."""
    for sub in _scandir_entries(os.path.join(session_entry.path, "subagents")):
        is_agent_jsonl = sub.name.startswith("agent-") and sub.name.endswith(".jsonl")
        if is_agent_jsonl and _entry_in_window(sub, earliest):
            groups.setdefault((slug, session_entry.name), []).append(sub.path)

"""Verify statusline_lib/spend_walk.py, the transcript discovery and line
parser behind the burn-rate window sum: _parse_pace_line edge cases (blank,
malformed, non-object, non-assistant, no or bad timestamp, duplicate id, too
old, Antigravity PLANNER_RESPONSE) and that a truncated line never poisons its
message id; _discover_pace_groups parent, subagent and Antigravity grouping,
mtime pruning and OSError skips.

Run from anywhere; imports from `agent-statusline` by path.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.spend_walk as spend_walk

_TEXT_ENCODING = "utf-8"
_WINDOW_START_TIMESTAMP = 1_700_000_000.0
# Window start for the discovery checks (a fixed past instant; mtimes pin to it).
_DISCOVERY_WIN_START = _WINDOW_START_TIMESTAMP


def _check_parse_pace_line_edge_cases(failures):
    """Cover the skip/return-None branches of _parse_pace_line."""
    win_start = _WINDOW_START_TIMESTAMP
    seen = set()

    # Blank line -> None (line 46)
    result = spend_walk._parse_pace_line(b"   \n", seen, win_start)
    if result is not None:
        failures.append(f"blank line should return None, got {result!r}")

    # Malformed JSON -> None (lines 49-50)
    result = spend_walk._parse_pace_line(b"not-json\n", seen, win_start)
    if result is not None:
        failures.append(f"malformed JSON should return None, got {result!r}")

    # Non-assistant role -> None
    non_assistant = json.dumps(
        {"message": {"role": "user"}, "timestamp": "2023-01-01T00:00:00Z"}
    )
    result = spend_walk._parse_pace_line(non_assistant.encode(), seen, win_start)
    if result is not None:
        failures.append(f"user role should return None, got {result!r}")

    # No timestamp -> None (line 61)
    no_ts = json.dumps({"message": {"role": "assistant", "id": "x1"}})
    result = spend_walk._parse_pace_line(no_ts.encode(), seen, win_start)
    if result is not None:
        failures.append(f"missing timestamp should return None, got {result!r}")

    # Bad timestamp format -> None (lines 64-65)
    bad_ts = json.dumps(
        {"message": {"role": "assistant", "id": "x2"}, "timestamp": "not-a-date"}
    )
    result = spend_walk._parse_pace_line(bad_ts.encode(), seen, win_start)
    if result is not None:
        failures.append(f"bad timestamp should return None, got {result!r}")

    # Too old (ts < earliest) -> None (line 67)
    too_old = json.dumps(
        {
            "message": {"role": "assistant", "id": "x3"},
            "timestamp": "2000-01-01T00:00:00Z",
        }
    )
    result = spend_walk._parse_pace_line(too_old.encode(), seen, win_start)
    if result is not None:
        failures.append(f"too-old timestamp should return None, got {result!r}")

    # Duplicate message id -> None (line 57)
    good_ts = (
        datetime.fromtimestamp(win_start + 60, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    good_line = json.dumps(
        {"message": {"role": "assistant", "id": "dup1"}, "timestamp": good_ts}
    )
    seen2 = set()
    result1 = spend_walk._parse_pace_line(good_line.encode(), seen2, win_start)
    if result1 is None:
        failures.append("first parse of good line should succeed")
    result2 = spend_walk._parse_pace_line(good_line.encode(), seen2, win_start)
    if result2 is not None:
        failures.append(f"duplicate id should return None, got {result2!r}")

    # Valid line with no id (id branch not taken) -> tuple
    no_id_line = json.dumps({"message": {"role": "assistant"}, "timestamp": good_ts})
    result3 = spend_walk._parse_pace_line(no_id_line.encode(), seen, win_start)
    if not isinstance(result3, tuple):
        failures.append(f"no-id assistant line should return tuple, got {result3!r}")


def _check_parse_pace_line_truncated_id_not_poisoned(failures):
    """A truncated line (same id, no/bad timestamp) must not mark the id as
    seen -- otherwise the later complete line with that id is wrongly dropped
    as a duplicate, silently undercounting spend."""
    win_start = _WINDOW_START_TIMESTAMP
    seen = set()

    truncated = json.dumps({"message": {"role": "assistant", "id": "trunc1"}})
    result_truncated = spend_walk._parse_pace_line(truncated.encode(), seen, win_start)
    if result_truncated is not None:
        failures.append(
            f"truncated line (no timestamp) should return None, got {result_truncated!r}"
        )

    good_ts = (
        datetime.fromtimestamp(win_start + 60, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    complete = json.dumps(
        {"message": {"role": "assistant", "id": "trunc1"}, "timestamp": good_ts}
    )
    result_complete = spend_walk._parse_pace_line(complete.encode(), seen, win_start)
    if result_complete is None:
        failures.append(
            "complete line following a truncated same-id line must not be "
            "dropped as a duplicate (id poisoned by the truncated line)"
        )


def _check_parse_pace_line_shapes(failures):
    """A JSON value that is not an object is skipped; an Antigravity
    PLANNER_RESPONSE line parses as an assistant turn."""
    win_start = _WINDOW_START_TIMESTAMP
    result = spend_walk._parse_pace_line(b"[1, 2]", set(), win_start)
    if result is not None:
        failures.append(f"non-object JSON should return None, got {result!r}")
    planner = json.dumps(
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 3,
            "created_at": "2023-11-14T22:14:20Z",
            "model": "gemini-3-pro",
            "input_tokens": 7,
        }
    )
    seen = set()
    result = spend_walk._parse_pace_line(planner.encode(), seen, win_start)
    if not result or result[2] != "gemini-3-pro" or "agy-step:3" not in seen:
        failures.append(f"PLANNER_RESPONSE should parse as a turn, got {result!r}")


class _StatRaisingEntry:
    """DirEntry stand-in whose stat() raises, for the unreadable-mtime branch."""

    name = "sess1.jsonl"
    path = os.path.join("nowhere", "sess1.jsonl")

    def is_dir(self, follow_symlinks=True):
        return False

    def stat(self, follow_symlinks=True):
        raise OSError("injected")


def _check_discover_pace_groups_oserror(failures):
    """Cover the OSError arms of the scandir walk: a missing/unreadable
    directory yields no entries, and an unreadable mtime skips the file
    instead of crashing the walk."""
    win_start = _DISCOVERY_WIN_START

    with tempfile.TemporaryDirectory() as tmp:
        missing = os.path.join(tmp, "does-not-exist")
        if spend_walk._scandir_entries(missing) != []:
            failures.append("_scandir_entries on a missing dir should return []")
        # A root that raises on scandir must fall out of discovery entirely.
        if spend_walk._discover_pace_groups([missing], win_start):
            failures.append("missing root should produce no groups")

    if spend_walk._entry_in_window(_StatRaisingEntry(), win_start):
        failures.append("_entry_in_window with a raising stat() should be False")

    # The stat-raises entry flows through the parent-file arm as a skip.
    with patch.object(
        spend_walk,
        "_scandir_entries",
        side_effect=[[_FakeDirEntry("slug1")], [_StatRaisingEntry()]],
    ):
        groups = spend_walk._discover_pace_groups(["fake-root"], win_start)
    if groups:
        failures.append(
            f"OSError in stat should skip files; got groups={list(groups.keys())}"
        )


class _FakeDirEntry:
    """Directory-shaped DirEntry stand-in for driving the walk without disk."""

    def __init__(self, name):
        self.name = name
        self.path = os.path.join("fake-root", name)

    def is_dir(self, follow_symlinks=True):
        return True


def _check_discover_pace_groups_skips_non_matches(failures):
    """Stray files at the root level (not slug dirs), non-jsonl files inside a
    slug dir, and non-agent files inside subagents/ are all skipped."""
    win_start = _DISCOVERY_WIN_START
    fresh = (win_start + 100, win_start + 100)

    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "projects")
        slug_dir = os.path.join(root, "slug1")
        sub_dir = os.path.join(slug_dir, "sess1", "subagents")
        os.makedirs(sub_dir)

        stray_root_file = os.path.join(root, "README.txt")
        stray_slug_file = os.path.join(slug_dir, "notes.txt")
        stray_sub_file = os.path.join(sub_dir, "not-an-agent.jsonl")
        keeper = os.path.join(sub_dir, "agent-x.jsonl")
        for path in (stray_root_file, stray_slug_file, stray_sub_file, keeper):
            with open(path, "w", encoding=_TEXT_ENCODING) as f:
                f.write("")
            os.utime(path, fresh)

        groups = spend_walk._discover_pace_groups([root], win_start)

    paths = [p for group in groups.values() for p in group]
    if [os.path.basename(p) for p in paths] != ["agent-x.jsonl"]:
        failures.append(f"non-matching entries should be skipped, got {paths!r}")


def _check_discover_pace_groups_subagent(failures):
    """Subagent transcripts (slug/session/subagents/agent-*.jsonl) group under
    their parent session's (slug, session_id) key alongside the parent JSONL,
    and files whose mtime predates the window are skipped (both globs).
    Fixture-only with pinned mtimes - must not depend on live ~/.claude data."""
    win_start = _DISCOVERY_WIN_START
    fresh = (win_start + 100, win_start + 100)
    stale = (win_start - 100, win_start - 100)

    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "projects")
        slug_dir = os.path.join(root, "slug1")
        os.makedirs(slug_dir)
        parent_path = os.path.join(slug_dir, "sess1.jsonl")
        with open(parent_path, "w", encoding=_TEXT_ENCODING) as f:
            f.write("")
        os.utime(parent_path, fresh)

        sub_dir = os.path.join(root, "slug1", "sess1", "subagents")
        os.makedirs(sub_dir)
        agent_path = os.path.join(sub_dir, "agent-x.jsonl")
        with open(agent_path, "w", encoding=_TEXT_ENCODING) as f:
            f.write("")
        os.utime(agent_path, fresh)

        # Too-old siblings in BOTH glob shapes: must be mtime-filtered out.
        stale_parent = os.path.join(slug_dir, "old.jsonl")
        with open(stale_parent, "w", encoding=_TEXT_ENCODING) as f:
            f.write("")
        os.utime(stale_parent, stale)
        stale_agent = os.path.join(sub_dir, "agent-old.jsonl")
        with open(stale_agent, "w", encoding=_TEXT_ENCODING) as f:
            f.write("")
        os.utime(stale_agent, stale)

        groups = spend_walk._discover_pace_groups([root], win_start)

    if set(groups) != {("slug1", "sess1")}:
        failures.append(
            f"subagent grouping: expected one (slug1, sess1) group, got {list(groups)!r}"
        )
    paths = groups.get(("slug1", "sess1")) or []
    if sorted(os.path.basename(p) for p in paths) != ["agent-x.jsonl", "sess1.jsonl"]:
        failures.append(
            f"subagent grouping: parent + agent JSONL should share the group, got {paths!r}"
        )


def _check_discover_pace_groups_antigravity_brain(failures):
    """An Antigravity brain root contributes each `<id>/.system_generated/
    logs/transcript.jsonl` as its own ("antigravity", <id>) group, mtime
    pruned like any transcript; other files under logs/ are skipped."""
    win_start = _DISCOVERY_WIN_START
    with tempfile.TemporaryDirectory() as tmp:
        brain = os.path.join(tmp, "brain")
        for session_id, stamp in (
            ("fresh", win_start + 100),
            ("stale", win_start - 100),
        ):
            logs = os.path.join(brain, session_id, ".system_generated", "logs")
            os.makedirs(logs)
            for name in ("transcript.jsonl", "other.log"):
                path = os.path.join(logs, name)
                with open(path, "w", encoding=_TEXT_ENCODING) as f:
                    f.write("")
                os.utime(path, (stamp, stamp))
        groups = spend_walk._discover_pace_groups([brain], win_start)
    paths = groups.get(("antigravity", "fresh")) or []
    if set(groups) != {("antigravity", "fresh")} or len(paths) != 1:
        failures.append(f"brain discovery: got {groups!r}")
    elif not paths[0].endswith("transcript.jsonl"):
        failures.append(f"brain discovery picked {paths[0]!r}")


def check(failures):
    _check_parse_pace_line_edge_cases(failures)
    _check_parse_pace_line_truncated_id_not_poisoned(failures)
    _check_parse_pace_line_shapes(failures)
    _check_discover_pace_groups_oserror(failures)
    _check_discover_pace_groups_skips_non_matches(failures)
    _check_discover_pace_groups_subagent(failures)
    _check_discover_pace_groups_antigravity_brain(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print(
        "OK: spend walk parser skips bad lines without poisoning ids;"
        " discovery groups parent, subagent and Antigravity transcripts"
    )


if __name__ == "__main__":
    main()

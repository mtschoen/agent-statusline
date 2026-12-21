"""Verify per-turn cost tracking (`last_turn_cost`) and rendering (`last $X.XX`).

Covers Claude and Antigravity transcripts, multi-step turns, non-prompt user
entries, duplicate message ids, zero-usage assistant entries, mid-request
prompt retention, headless step fallback, subagent exclusion, incremental
StateTables.walk_for parity (including interleaved subagents and rewalk),
format_last_turn_cost edge cases, and end-to-end render_claude_statusline.
"""

import json
import os
import re
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from statusline_lib import format_last_turn_cost, walk_transcript
from statusline_lib.cost import _cost_for_turn
from statusline_lib.costfmt import _SUBAGENT_COST_COLOR
from statusline_lib.render_claude import render_claude_statusline
from statusline_lib.server_state import StateTables

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_MODEL = "claude-opus-4-8"
_NOW = 1_700_000_000.0


def _strip(text):
    return _ANSI_RE.sub("", text)


def _close(a, b, tol=1e-9):
    return abs(a - b) <= tol


def _write_jsonl(path, entries):
    with open(path, "w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")


def _append_jsonl(path, entries):
    with open(path, "a", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")


def _usage(inp=0, read=0, write=0, out=0):
    return {
        "input_tokens": inp,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "output_tokens": out,
    }


def _assistant(mid, usage=None, model=_MODEL):
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "id": mid,
            "model": model,
            "usage": usage or _usage(),
        },
    }


def _user(content, **extra):
    entry = {"type": "user", "message": {"role": "user", "content": content}}
    entry.update(extra)
    return entry


def _check_claude_multi_turn(failures):
    u1a = _usage(inp=1_100, read=110_000, write=51_000, out=2_100)
    u1b = _usage(inp=500, read=150_000, write=10_000, out=1_100)
    u2 = _usage(inp=2_200, read=800_000, write=40_000, out=4_000)
    turn1_expected = _cost_for_turn(u1a, _MODEL) + _cost_for_turn(u1b, _MODEL)
    turn2_expected = _cost_for_turn(u2, _MODEL)

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "claude.jsonl")
        entries = [
            _user("Turn 1 prompt"),
            _assistant("m1a", u1a),
            _assistant("m1a", u1a),
            _user([{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
            _user("meta note", isMeta=True),
            _user("sidechain note", isSidechain=True),
            _user("<local-command-stdout>ok</local-command-stdout>"),
            _assistant("m1b", u1b),
            _assistant("m1z"),
        ]
        _write_jsonl(path, entries)
        walk = walk_transcript(path)
        if not _close(walk["last_turn_cost"], turn1_expected):
            failures.append(
                f"claude turn 1 cost wrong: got {walk['last_turn_cost']}, want {turn1_expected}"
            )

        _append_jsonl(path, [_user("Turn 2 prompt"), _assistant("m2z")])
        walk_mid = walk_transcript(path)
        if not _close(walk_mid["last_turn_cost"], turn1_expected):
            failures.append(
                f"mid-request prompt clobbered last_turn_cost: got {walk_mid['last_turn_cost']}, want {turn1_expected}"
            )

        _append_jsonl(path, [_assistant("m2a", u2)])
        walk_after = walk_transcript(path)
        if not _close(walk_after["last_turn_cost"], turn2_expected):
            failures.append(
                f"claude turn 2 cost wrong: got {walk_after['last_turn_cost']}, want {turn2_expected}"
            )


def _check_agy_multi_turn(failures):
    agy_model = "gemini-4-neon-medium"
    u2 = _usage(inp=5_000, read=600_000, out=3_000)
    expected = _cost_for_turn(u2, agy_model)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "agy.jsonl")
        entries = [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "First"},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 1,
                "model": agy_model,
                "input_tokens": 1_200,
                "cache_read_tokens": 120_000,
                "output_tokens": 1_200,
            },
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Second"},
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "model": agy_model,
                "input_tokens": 5_000,
                "cache_read_tokens": 600_000,
                "output_tokens": 3_000,
            },
        ]
        _write_jsonl(path, entries)
        walk = walk_transcript(path)
        if not _close(walk["last_turn_cost"], expected):
            failures.append(
                f"agy turn 2 cost wrong: got {walk['last_turn_cost']}, want {expected}"
            )


def _check_headless_fallback_to_last_step(failures):
    u1 = _usage(inp=1_300, read=130_000, write=20_000, out=1_300)
    u2 = _usage(inp=1_400, read=500_000, out=2_400)
    expected_step = _cost_for_turn(u2, _MODEL)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "headless.jsonl")
        _write_jsonl(path, [_assistant("h1", u1), _assistant("h2", u2)])
        walk = walk_transcript(path)
        if walk["user_prompts"] != 0:
            failures.append(
                f"headless expected 0 user_prompts, got {walk['user_prompts']}"
            )
        if not _close(walk["last_turn_cost"], expected_step):
            failures.append(
                f"headless should fall back to last_step_cost ({expected_step}), got {walk['last_turn_cost']}"
            )
        if _close(walk["last_turn_cost"], walk["cost"]):
            failures.append("headless last_turn_cost must not equal whole session cost")


def _check_subagent_exclusion_and_incremental_parity(failures):
    with tempfile.TemporaryDirectory() as tmp:
        parent = os.path.join(tmp, "session.jsonl")
        sub_dir = os.path.join(tmp, "session", "subagents")
        os.makedirs(sub_dir, exist_ok=True)
        sub = os.path.join(sub_dir, "agent-a1.jsonl")

        tables = StateTables(clock=lambda: _NOW)
        entry = tables.touch_session("s1", parent)

        _write_jsonl(
            parent,
            [
                _user("Turn 1"),
                _assistant(
                    "p1", _usage(inp=1_500, read=140_000, write=52_000, out=1_500)
                ),
            ],
        )
        _write_jsonl(
            sub,
            [
                _user("Subagent task prompt"),
                _assistant(
                    "sub1", _usage(inp=5_500, read=900_000, write=200_000, out=10_000)
                ),
            ],
        )
        inc1 = tables.walk_for(entry)
        shot1 = walk_transcript(parent, include_subagents=True)
        parent_only1 = walk_transcript(parent, include_subagents=False)
        if not _close(shot1["last_turn_cost"], parent_only1["last_turn_cost"]):
            failures.append(
                f"subagent changed last_turn_cost: with={shot1['last_turn_cost']}, without={parent_only1['last_turn_cost']}"
            )
        if not _close(inc1["last_turn_cost"], shot1["last_turn_cost"]):
            failures.append(
                f"incremental step 1 mismatch: inc={inc1['last_turn_cost']}, shot={shot1['last_turn_cost']}"
            )

        _append_jsonl(
            sub, [_assistant("sub2", _usage(inp=2_500, read=400_000, out=5_000))]
        )
        _append_jsonl(parent, [_user("Turn 2")])
        inc2 = tables.walk_for(entry)
        shot2 = walk_transcript(parent, include_subagents=True)
        if not _close(inc2["last_turn_cost"], shot2["last_turn_cost"]):
            failures.append(
                f"incremental mid-turn mismatch: inc={inc2['last_turn_cost']}, shot={shot2['last_turn_cost']}"
            )

        _append_jsonl(
            parent,
            [
                _assistant(
                    "p2", _usage(inp=2_600, read=600_000, write=30_000, out=3_100)
                )
            ],
        )
        inc3 = tables.walk_for(entry)
        shot3 = walk_transcript(parent, include_subagents=True)
        if not _close(inc3["last_turn_cost"], shot3["last_turn_cost"]):
            failures.append(
                f"incremental turn 2 mismatch: inc={inc3['last_turn_cost']}, shot={shot3['last_turn_cost']}"
            )

        _write_jsonl(
            parent,
            [
                _user("Rewritten"),
                _assistant("p3", _usage(inp=1_600, read=200_000, out=1_600)),
            ],
        )
        inc4 = tables.walk_for(entry)
        shot4 = walk_transcript(parent, include_subagents=True)
        if entry.rewalk_count != 1:
            failures.append(f"expected 1 rewalk after shrink, got {entry.rewalk_count}")
        if not _close(inc4["last_turn_cost"], shot4["last_turn_cost"]):
            failures.append(
                f"incremental post-rewalk mismatch: inc={inc4['last_turn_cost']}, shot={shot4['last_turn_cost']}"
            )


def _check_format_last_turn_cost(failures):
    for bad in (None, 0, 0.0, -1.5):
        if format_last_turn_cost(bad) != "":
            failures.append(
                f"format_last_turn_cost({bad!r}) must return '', got {format_last_turn_cost(bad)!r}"
            )
    formatted = format_last_turn_cost(1.234)
    if _strip(formatted) != "last $1.23" or _SUBAGENT_COST_COLOR not in formatted:
        failures.append(f"format_last_turn_cost(1.234) unexpected: {formatted!r}")


def _render_line2(payload, tmp, walk):
    out = render_claude_statusline(
        payload, tmp, walk, _NOW, state_directory=tmp, session_count=1
    )
    return _strip(out.splitlines()[1])


def _check_end_to_end_render(failures):
    env_keys = (
        "STATUSLINE_PREFS_PATH",
        "STATUSLINE_RENDER_TIMING",
        "STATUSLINE_FABLE_QUOTA",
        "STATUSLINE_FABLE_QUOTA_HOST",
        "STATUSLINE_COMPACT",
        "STATUSLINE_HIDE_COST",
        "COLUMNS",
    )
    saved = {k: os.environ.get(k) for k in env_keys}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["STATUSLINE_PREFS_PATH"] = os.path.join(tmp, "prefs.json")
            os.environ["STATUSLINE_RENDER_TIMING"] = "0"
            os.environ["STATUSLINE_FABLE_QUOTA"] = "off"
            os.environ["STATUSLINE_FABLE_QUOTA_HOST"] = "off"
            os.environ.pop("COLUMNS", None)

            transcript = os.path.join(tmp, "e2e.jsonl")
            _write_jsonl(
                transcript,
                [
                    _user("Turn 1"),
                    _assistant(
                        "e1", _usage(inp=1_700, read=170_000, write=55_000, out=2_200)
                    ),
                    _user("Turn 2"),
                    _assistant(
                        "e2",
                        _usage(inp=2_700, read=1_500_000, write=100_000, out=8_000),
                    ),
                ],
            )
            walk = walk_transcript(transcript)
            payload = {
                "session_id": "11111111-2222-3333-4444-555555555555",
                "transcript_path": transcript,
                "cwd": tmp,
                "workspace": {"project_dir": tmp, "current_dir": tmp},
                "model": {"id": _MODEL, "display_name": "Opus 4.8"},
                "context_window": {"context_window_size": 1_000_000},
                "cost": {"total_cost_usd": round(walk["cost"], 4)},
            }

            os.environ["STATUSLINE_COMPACT"] = "0"
            os.environ["STATUSLINE_HIDE_COST"] = "0"
            line2_full = _render_line2(payload, tmp, walk)
            expected_tag = f"last ${walk['last_turn_cost']:.2f}"
            if f"| {expected_tag}" not in line2_full:
                failures.append(
                    f"end-to-end full line 2 missing {expected_tag!r}: {line2_full!r}"
                )

            os.environ["STATUSLINE_HIDE_COST"] = "1"
            line2_hidden = _render_line2(payload, tmp, walk)
            if "last $" in line2_hidden or "$" in line2_hidden:
                failures.append(
                    f"STATUSLINE_HIDE_COST=1 leaked cost into line 2: {line2_hidden!r}"
                )

            os.environ["STATUSLINE_HIDE_COST"] = "0"
            os.environ["STATUSLINE_COMPACT"] = "1"
            line2_compact = _render_line2(payload, tmp, walk)
            if "last $" in line2_compact:
                failures.append(
                    f"STATUSLINE_COMPACT=1 must drop last_turn_cost: {line2_compact!r}"
                )

            os.environ["STATUSLINE_COMPACT"] = "auto"
            os.environ["COLUMNS"] = "60"
            line2_narrow = _render_line2(payload, tmp, walk)
            if "last $" in line2_narrow:
                failures.append(
                    f"narrow $COLUMNS=60 must drop last_turn_cost: {line2_narrow!r}"
                )
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main():
    failures = []
    _check_claude_multi_turn(failures)
    _check_agy_multi_turn(failures)
    _check_headless_fallback_to_last_step(failures)
    _check_subagent_exclusion_and_incremental_parity(failures)
    _check_format_last_turn_cost(failures)
    _check_end_to_end_render(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: last_turn_cost tracking, formatting, and line-2 wiring verified")


if __name__ == "__main__":
    main()

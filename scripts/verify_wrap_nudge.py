"""Verify the wrap nudge: the shared state-file contract
(``statusline_lib/nudge.py``) and the hook entry point (``wrap_nudge.py``).

Covers the threshold gate, the one-shot marker, the producer/consumer file
round-trip, corrupt/absent state, concurrent-session keying, and an end-to-end
run of the actual hook script via a subprocess with ``CLAUDE_STATE_DIR`` pointed
at a temp dir (so the test never touches the real ``~/.claude/state``).

Run from anywhere; imports from agent-statusline by path.
"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import wrap_nudge
from statusline_lib.nudge import (
    NUDGE_SOFT_CEILING_TOKENS,
    NUDGE_THRESHOLD_TOKENS,
    ctx_state_path,
    marker_path,
    nudge_stage,
    read_ctx_sample,
    read_ctx_used,
    read_marker,
    select_newest_ctx_used,
    should_nudge,
    write_ctx_state,
    write_marker,
)

SID = "test-session-abc123"
OTHER = "other-session-def456"
_TEXT_ENCODING = "utf-8"
_HOOK_TIMEOUT = 30


def check_threshold(failures):
    with tempfile.TemporaryDirectory() as tmp:
        if should_nudge(NUDGE_THRESHOLD_TOKENS - 1, SID, state_dir=tmp):
            failures.append("below threshold should not nudge")
        if not should_nudge(NUDGE_THRESHOLD_TOKENS, SID, state_dir=tmp):
            failures.append("at threshold with no marker should nudge")
        if not should_nudge(NUDGE_THRESHOLD_TOKENS + 50_000, SID, state_dir=tmp):
            failures.append("above threshold with no marker should nudge")
        if should_nudge(None, SID, state_dir=tmp):
            failures.append("missing occupancy (None) should not nudge")


def check_one_shot(failures):
    with tempfile.TemporaryDirectory() as tmp:
        if not should_nudge(250_000, SID, state_dir=tmp):
            failures.append("first crossing should nudge")
        write_marker(SID, state_dir=tmp)
        if not os.path.exists(marker_path(SID, state_dir=tmp)):
            failures.append("write_marker should create the marker file")
        if should_nudge(250_000, SID, state_dir=tmp):
            failures.append("second crossing (marker present) should stay silent")


def check_roundtrip(failures):
    with tempfile.TemporaryDirectory() as tmp:
        if read_ctx_used(SID, state_dir=tmp) is not None:
            failures.append("absent state file should read as None")
        write_ctx_state(SID, 234_567, 1_000_000, now=1000.0, state_dir=tmp)
        if read_ctx_used(SID, state_dir=tmp) != 234_567:
            failures.append("ctx round-trip should return the written occupancy")
        write_ctx_state("", 999_999, 1_000_000, now=1000.0, state_dir=tmp)
        if read_ctx_used("", state_dir=tmp) is not None:
            failures.append("empty session id should not produce readable state")


def check_unchanged_occupancy_is_not_rewritten(failures):
    # Every render reports occupancy; an idle session reports the same one.
    with tempfile.TemporaryDirectory() as tmp:
        write_ctx_state(SID, 234_567, 1_000_000, now=2000.0, state_dir=tmp)
        write_ctx_state(SID, 234_567, 1_000_000, now=2003.0, state_dir=tmp)
        if read_ctx_sample(SID, state_dir=tmp) != (234_567, 2000.0):
            failures.append("unchanged occupancy must leave the state file alone")
        write_ctx_state(SID, 240_000, 1_000_000, now=2006.0, state_dir=tmp)
        if read_ctx_sample(SID, state_dir=tmp) != (240_000, 2006.0):
            failures.append("changed occupancy must be written")
        write_ctx_state(SID, 240_000, 200_000, now=2009.0, state_dir=tmp)
        if read_ctx_sample(SID, state_dir=tmp) != (240_000, 2009.0):
            failures.append("a changed window size must be written")
        with open(
            ctx_state_path(SID, state_dir=tmp), "w", encoding=_TEXT_ENCODING
        ) as handle:
            handle.write("[1, 2]")
        write_ctx_state(SID, 240_000, 200_000, now=2012.0, state_dir=tmp)
        if read_ctx_used(SID, state_dir=tmp) != 240_000:
            failures.append("a damaged state file must be rewritten")


def check_non_string_session_id(failures):
    # A harness sending a non-string session id (e.g. int) must not crash
    # _sanitize's char-filter iteration -- coerce to str first. Caught live
    # via fuzzing statusline.py with {"session_id": 987654}: write_ctx_state
    # -> ctx_state_path -> _sanitize raised "TypeError: 'int' object is not
    # iterable" *before* write_ctx_state's own try/except OSError guard, so
    # it wasn't swallowed like the other best-effort state-write failures.
    with tempfile.TemporaryDirectory() as tmp:
        write_ctx_state(987654, 234_567, 1_000_000, now=1000.0, state_dir=tmp)
        if read_ctx_used(987654, state_dir=tmp) != 234_567:
            failures.append("non-string session id should coerce to str, not crash")


def check_corrupt(failures):
    with tempfile.TemporaryDirectory() as tmp:
        path = ctx_state_path(SID, state_dir=tmp)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            f.write("{ not valid json")
        if read_ctx_used(SID, state_dir=tmp) is not None:
            failures.append("corrupt state file should read as None (no nudge)")


def check_concurrent_keying(failures):
    with tempfile.TemporaryDirectory() as tmp:
        write_ctx_state(SID, 250_000, 1_000_000, now=1.0, state_dir=tmp)
        write_ctx_state(OTHER, 30_000, 1_000_000, now=1.0, state_dir=tmp)
        if not should_nudge(read_ctx_used(SID, state_dir=tmp), SID, state_dir=tmp):
            failures.append("crossed session should nudge")
        if should_nudge(read_ctx_used(OTHER, state_dir=tmp), OTHER, state_dir=tmp):
            failures.append("quiet concurrent session should not nudge")
        write_marker(SID, state_dir=tmp)
        if should_nudge(read_ctx_used(SID, state_dir=tmp), SID, state_dir=tmp):
            failures.append("marking one session must not leave it firing")
        if should_nudge(read_ctx_used(OTHER, state_dir=tmp), OTHER, state_dir=tmp):
            failures.append("marking one session must not nudge the other")


def _run_hook(tmp, payload):
    """Invoke the real hook script with CLAUDE_STATE_DIR pointed at ``tmp``."""
    return subprocess.run(
        [sys.executable, os.path.join(REPO, "wrap_nudge.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_STATE_DIR": tmp},
        timeout=_HOOK_TIMEOUT,
        check=False,
    )


def check_hook_subprocess(failures):
    with tempfile.TemporaryDirectory() as tmp:
        write_ctx_state(SID, 260_000, 1_000_000, now=1.0, state_dir=tmp)
        first = _run_hook(tmp, {"session_id": SID, "prompt": "hi"})
        if first.returncode != 0:
            failures.append(f"hook should exit 0 (got {first.returncode})")
        if "additionalContext" not in first.stdout:
            failures.append("hook should emit additionalContext when over threshold")
        if not os.path.exists(marker_path(SID, state_dir=tmp)):
            failures.append("hook should write the one-shot marker")

        second = _run_hook(tmp, {"session_id": SID, "prompt": "hi again"})
        if second.stdout.strip():
            failures.append("second hook run should be silent (one-shot)")

        write_ctx_state(OTHER, 30_000, 1_000_000, now=1.0, state_dir=tmp)
        quiet = _run_hook(tmp, {"session_id": OTHER})
        if quiet.stdout.strip():
            failures.append("below-threshold session should emit nothing")


def check_format_nudge(failures):
    # nudge.py lines 37-39: format_nudge builds the additionalContext string.
    from statusline_lib.nudge import NUDGE_SOFT_CEILING_TOKENS, format_nudge

    out = format_nudge(260_000)
    if "260K" not in out:
        failures.append(f"format_nudge should mention 260K tokens; got {out!r}")
    ceiling_k = NUDGE_SOFT_CEILING_TOKENS // 1000
    if f"~{ceiling_k}K" not in out:
        failures.append(
            f"format_nudge should mention the soft ceiling ~{ceiling_k}K; got {out!r}"
        )
    for phrase in (
        "soft signal",
        "natural stopping point",
        "run the wrap skill",
        "wrap skill in chain mode",
        "handoff",
        "fresh background session",
        "no hard ceiling",
        "wrap or chain already happened",
        "owner declined",
    ):
        if phrase not in out:
            failures.append(f"format_nudge should mention {phrase!r}; got {out!r}")
    if "\u2014" in out:
        failures.append(f"format_nudge must not contain an em dash; got {out!r}")
    out_300 = format_nudge(305_000, stage="300k")
    if "305K" not in out_300 or "past the ~300K soft ceiling" not in out_300:
        failures.append(f"format_nudge 300k escalation text wrong: {out_300!r}")


def check_write_ctx_state_oserror(failures):
    # nudge.py lines 88-91: write_ctx_state swallows OSError from an unwritable path.
    # Point state_dir at a path inside a nonexistent parent so makedirs itself raises.
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        # A file in tmp that we treat as a directory in the state_dir argument --
        # putting a file where makedirs expects to create a directory triggers OSError.
        blocker = os.path.join(tmp, "not_a_dir")
        with open(blocker, "w", encoding=_TEXT_ENCODING) as f:
            f.write("blocker")
        bad_state_dir = os.path.join(blocker, "subdir")
        # Must not raise; nudge degrades silently.
        write_ctx_state(SID, 260_000, 1_000_000, now=1.0, state_dir=bad_state_dir)


def check_write_marker_oserror(failures):
    # nudge.py lines 128-131: write_marker swallows OSError from an unwritable path.
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        blocker = os.path.join(tmp, "not_a_dir")
        with open(blocker, "w", encoding=_TEXT_ENCODING) as f:
            f.write("blocker")
        bad_state_dir = os.path.join(blocker, "subdir")
        # Must not raise; worst case is a repeat nudge on the next prompt.
        write_marker(SID, state_dir=bad_state_dir)


def check_two_stage_markers(failures):
    with tempfile.TemporaryDirectory() as tmp:
        if nudge_stage(250_000, SID, state_dir=tmp) != "250k":
            failures.append("250K crossing should yield stage '250k'")
        write_marker(SID, state_dir=tmp, stage="250k")
        if read_marker(SID, state_dir=tmp) != "250k":
            failures.append("read_marker should return '250k'")
        if should_nudge(299_999, SID, state_dir=tmp):
            failures.append("after 250k marker, 299,999 should stay silent")
        if nudge_stage(NUDGE_SOFT_CEILING_TOKENS, SID, state_dir=tmp) != "300k":
            failures.append("after 250k marker, 300K should escalate to '300k'")
        write_marker(SID, state_dir=tmp, stage="300k")
        if should_nudge(350_000, SID, state_dir=tmp):
            failures.append("after 300k marker, 350K should stay silent")

        with open(
            marker_path(OTHER, state_dir=tmp), "w", encoding=_TEXT_ENCODING
        ) as handle:
            handle.write("\n")
        if read_marker(OTHER, state_dir=tmp) != "fired":
            failures.append("blank marker file should read as legacy 'fired'")
        if should_nudge(350_000, OTHER, state_dir=tmp):
            failures.append("legacy 'fired' marker must suppress 300K too")


def _run_agy_hook(tmp, payload):
    return subprocess.run(
        [
            sys.executable,
            os.path.join(REPO, "wrap_nudge.py"),
            "--statusline-platform",
            "antigravity",
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_STATE_DIR": tmp},
        timeout=_HOOK_TIMEOUT,
        check=False,
    )


def check_agy_preinvocation_subprocess(failures):
    with tempfile.TemporaryDirectory() as tmp:
        agy_sid = "agy-conv-1"
        transcript = os.path.join(tmp, "transcript.jsonl")
        with open(transcript, "w", encoding=_TEXT_ENCODING) as handle:
            handle.write(
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T01:00:00Z",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 250_000,
                        "output_tokens": 400,
                    }
                )
                + "\n"
            )
        agy_payload = {
            "conversationId": agy_sid,
            "hookEventName": "PreInvocation",
            "transcriptPath": transcript,
        }
        first = _run_agy_hook(tmp, agy_payload)
        first_json = json.loads(first.stdout or "null")
        if not isinstance(first_json, dict) or "injectSteps" not in first_json:
            failures.append(
                f"AGY 250K hook should emit injectSteps, got {first.stdout!r}"
            )
        if json.loads(_run_agy_hook(tmp, agy_payload).stdout or "null") != {}:
            failures.append("AGY silent run between 250K and 300K must emit {}")
        newer_render_ts = datetime(2026, 12, 3, 1, 5, tzinfo=timezone.utc).timestamp()
        write_ctx_state(agy_sid, 305_000, 1_048_576, now=newer_render_ts, state_dir=tmp)
        escalated = _run_agy_hook(tmp, agy_payload)
        if (
            "injectSteps" not in (json.loads(escalated.stdout or "null") or {})
            or "305K" not in escalated.stdout
        ):
            failures.append(f"AGY 300K escalation failed, got {escalated.stdout!r}")
        if json.loads(_run_agy_hook(tmp, agy_payload).stdout or "null") != {}:
            failures.append("AGY post-300K run must emit {}")


def _check_sample_parsing_and_selection_edges(failures, tmp):
    path = ctx_state_path(SID, state_dir=tmp)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for invalid_payload in ("[1, 2]", '{"ctx_used": true}', '{"ctx_used": "bad"}'):
        with open(path, "w", encoding=_TEXT_ENCODING) as handle:
            handle.write(invalid_payload)
        if read_ctx_used(SID, state_dir=tmp) is not None:
            failures.append(f"invalid payload {invalid_payload} must read as None")
    write_ctx_state(SID, 0, 1_000_000, now=10.0, state_dir=tmp)
    if read_ctx_sample(SID, state_dir=tmp) is not None:
        failures.append("zero ctx_used must not count as a usable sample")
    with open(path, "w", encoding=_TEXT_ENCODING) as handle:
        json.dump({"ctx_used": 120_000, "ts": True}, handle)
    if read_ctx_sample(SID, state_dir=tmp) != (120_000, None):
        failures.append("boolean ts must normalize to None")
    if select_newest_ctx_used(None, None) is not None:
        failures.append("select_newest_ctx_used(None, None) must be None")
    if select_newest_ctx_used((200_000, None), None) != 200_000:
        failures.append("state-only sample must return state occupancy")
    if select_newest_ctx_used((310_000, None), (80_000, 20.0)) != 80_000:
        failures.append("timestamped planner sample must beat untimestamped state")
    if select_newest_ctx_used((80_000, 20.0), (310_000, None)) != 80_000:
        failures.append("timestamped state sample must beat untimestamped planner")


def _write_planner_line(path, mode, step_index, created_at, cache_tokens, pad=0):
    record = {
        "step_index": step_index,
        "type": "PLANNER_RESPONSE",
        "created_at": created_at,
        "input_tokens": 5_000,
        "cache_read_tokens": cache_tokens,
    }
    if pad:
        record["content"] = "x" * pad
    with open(path, mode, encoding=_TEXT_ENCODING) as handle:
        handle.write(json.dumps(record) + "\n")


def check_compaction_descent_and_large_tail_record(failures):
    with tempfile.TemporaryDirectory() as tmp:
        _check_sample_parsing_and_selection_edges(failures, tmp)
        original_env = os.environ.get("CLAUDE_STATE_DIR")
        os.environ["CLAUDE_STATE_DIR"] = tmp
        try:
            headless_tx = os.path.join(tmp, "headless-70k.jsonl")
            _write_planner_line(
                headless_tx, "w", 1, "2026-12-03T01:00:00Z", 250_000, pad=70_000
            )
            headless_out = wrap_nudge.run_payload(
                {
                    "conversationId": "agy-headless-70k",
                    "hookEventName": "PreInvocation",
                    "transcriptPath": headless_tx,
                }
            )
            if not headless_out or "255K" not in headless_out:
                failures.append(f"70KB headless 255K record failed: {headless_out!r}")

            compacted_sid = "agy-compacted"
            compacted_tx = os.path.join(tmp, "compacted.jsonl")
            write_marker(compacted_sid, state_dir=tmp, stage="250k")
            older_ts = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc).timestamp()
            write_ctx_state(
                compacted_sid, 310_000, 1_048_576, now=older_ts, state_dir=tmp
            )
            _write_planner_line(
                compacted_tx, "w", 8, "2026-12-03T01:05:00Z", 75_000, pad=70_000
            )
            compacted_payload = {
                "conversationId": compacted_sid,
                "hookEventName": "PreInvocation",
                "transcriptPath": compacted_tx,
            }
            if wrap_nudge.run_payload(compacted_payload) is not None:
                failures.append(
                    "newer 80K planner record after compaction must not escalate"
                )
            if read_marker(compacted_sid, state_dir=tmp) != "250k":
                failures.append("compacted session must preserve 250k marker")

            _write_planner_line(compacted_tx, "a", 9, "2026-12-03T01:10:00Z", 300_000)
            refilled_out = wrap_nudge.run_payload(compacted_payload)
            if not refilled_out or "305K" not in refilled_out:
                failures.append(f"refilled 305K escalation failed: {refilled_out!r}")
            if read_marker(compacted_sid, state_dir=tmp) != "300k":
                failures.append("refilled escalation should record 300k marker")
        finally:
            if original_env is None:
                os.environ.pop("CLAUDE_STATE_DIR", None)
            else:
                os.environ["CLAUDE_STATE_DIR"] = original_env


def main():
    failures = []
    for check in (
        check_threshold,
        check_one_shot,
        check_roundtrip,
        check_unchanged_occupancy_is_not_rewritten,
        check_non_string_session_id,
        check_corrupt,
        check_concurrent_keying,
        check_hook_subprocess,
        check_format_nudge,
        check_write_ctx_state_oserror,
        check_write_marker_oserror,
        check_two_stage_markers,
        check_agy_preinvocation_subprocess,
        check_compaction_descent_and_large_tail_record,
    ):
        check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: wrap nudge fires once past threshold, keyed per session")


if __name__ == "__main__":
    main()

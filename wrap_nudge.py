"""Wrap-nudge hook for Antigravity CLI (PreInvocation) and Claude-compatible
UserPromptSubmit hooks: nudges at 250K tokens and escalates once at 300K tokens
(threshold rationale in ``statusline_lib/nudge.py``).

Reads the per-session occupancy file written by ``statusline.py`` and, on
Antigravity CLI, falls back to the tail of ``transcriptPath`` so headless or
rapid multi-step turns still observe live prompt token occupancy. On
Antigravity it always emits valid JSON on stdout (``injectSteps`` when firing,
``{}`` when silent or on error); on UserPromptSubmit it emits
``hookSpecificOutput`` when firing and stays silent otherwise.
"""

import datetime
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from python_floor import is_too_old, too_old_message


def _is_antigravity_argv():
    argv = sys.argv
    for index, argument in enumerate(argv):
        if argument == "--statusline-platform" and index + 1 < len(argv):
            return argv[index + 1] == "antigravity"
        if argument == "--statusline-platform=antigravity":
            return True
    return os.environ.get("STATUSLINE_PLATFORM") == "antigravity"


# Fail loudly on an interpreter below 3.9, with exit 0 so the prompt is never
# blocked. Stderr may be redirected to a log by the installed command, so the
# user-visible copy goes to stdout as a systemMessage (`{}` for Antigravity,
# which parses hook stdout against its own schema). Avoids f-strings and
# annotations so old Python interpreters reach this guard.
if is_too_old(sys.version_info):
    _MESSAGE = too_old_message(sys.version_info, sys.executable, "wrap_nudge")
    print(_MESSAGE, file=sys.stderr)
    if _is_antigravity_argv():
        sys.stdout.write("{}\n")
    else:
        sys.stdout.write(json.dumps({"systemMessage": _MESSAGE}) + "\n")
    sys.exit(0)

from statusline_lib.agy_transcript import read_tail_ctx_sample
from statusline_lib.base import app_dir, platform_name
from statusline_lib.nudge import (
    format_nudge,
    nudge_stage,
    read_ctx_sample,
    select_newest_ctx_used,
    write_marker,
)


def _log_error(message):
    """Best-effort append a timestamped line to the hook's error log."""
    try:
        log = os.path.join(app_dir(), "wrap_nudge_hook.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(stamp + " " + message + "\n")
    except OSError:
        # Logging is best-effort; never turn a log write failure into a hook crash.
        pass


def _is_antigravity_payload(payload):
    if platform_name() == "antigravity":
        return True
    if not isinstance(payload, dict):
        return False
    return (
        payload.get("hookEventName") == "PreInvocation" or "conversationId" in payload
    )


def _emit_claude(context_text):
    """Print the UserPromptSubmit additionalContext envelope to stdout."""
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context_text,
            }
        },
        sys.stdout,
    )


def _emit_antigravity(context_text):
    """Print the Antigravity PreInvocation injectSteps envelope (or `{}`)."""
    if not context_text:
        sys.stdout.write("{}\n")
        return
    json.dump(
        {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": context_text,
                    }
                }
            ]
        },
        sys.stdout,
    )


def _resolve_occupancy(payload, session_id, is_antigravity):
    state_sample = read_ctx_sample(session_id)
    if not is_antigravity:
        return state_sample[0] if state_sample is not None else None
    raw_transcript = (
        payload.get("transcriptPath") or payload.get("transcript_path") or ""
    )
    transcript_sample = read_tail_ctx_sample(raw_transcript, session_id)
    return select_newest_ctx_used(state_sample, transcript_sample)


def _parse_payload(stdin_text):
    try:
        parsed = json.loads(stdin_text or "{}")
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def run_payload(payload):
    """Core decision over an already-parsed payload dict. Returns context text
    or None."""
    if not payload:
        return None
    session_id = (
        payload.get("session_id")
        or payload.get("conversation_id")
        or payload.get("conversationId")
        or ""
    )
    if not session_id:
        return None
    is_antigravity = _is_antigravity_payload(payload)
    ctx_used = _resolve_occupancy(payload, session_id, is_antigravity)
    stage = nudge_stage(ctx_used, session_id)
    if stage is None:
        return None
    write_marker(session_id, stage=stage)
    return format_nudge(ctx_used, stage=stage)


def run(stdin_text):
    """Core decision, separated from I/O for testing. Returns the context string
    to emit, or None to stay silent."""
    return run_payload(_parse_payload(stdin_text))


def main():
    raw_stdin = sys.stdin.read()
    payload = _parse_payload(raw_stdin)
    is_antigravity = _is_antigravity_payload(payload)
    context_text = run_payload(payload)
    if is_antigravity:
        _emit_antigravity(context_text)
    elif context_text:
        _emit_claude(context_text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        _log_error(
            "wrap_nudge.py raised: " + traceback.format_exc().replace("\n", " | ")
        )
        if _is_antigravity_argv():
            sys.stdout.write("{}\n")
        sys.exit(0)

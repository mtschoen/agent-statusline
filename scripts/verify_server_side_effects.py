"""Verify the resident server's side effects beyond the reply text: the
`.statusline-input.log` / `.subagent-statusline-input.log` dumps and the
render-timer duration record it writes for every render it serves (see
server_render.write_debug_input_log and server_render.record_render_timing
for why each exists).

Reuses scripts/verify_server_requests.py's fixtures (the isolated HOME, the
fixture transcript, `_server()`/`_claude_payload()`) by import rather than
rebuilding them, so the two files can never drift on what "the fixture home"
means. No socket is involved here either, same as verify_server_requests.py:
handle_request is driven directly.

Run from anywhere; imports from agent-statusline by path.
"""

import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from verify_server_requests import (
    _SESSION_ID,
    _STATE_DIR,
    _claude_payload,
    _server,
    _subagent_payload,
)

from statusline_lib import render_claude, server_render, utilization_log
from statusline_lib.base import SPINNER_FRAMES
from statusline_lib.render_subagent import _MAIN_INPUT_LOG
from statusline_lib.rendertimer import read_previous
from statusline_lib.server_jobs import WorkerPool
from statusline_lib.server_render import _SUBAGENT_INPUT_LOG

_ENCODING = "utf-8"
# Only a guard against a hang when the event never fires; no check asserts on it.
_HANG_GUARD_SECONDS = 2.0


def check_a_claude_request_writes_the_input_log(failures):
    server = _server()
    payload = _claude_payload()
    server.handle_request({"kind": "claude", "payload": payload})
    with open(_MAIN_INPUT_LOG, encoding=_ENCODING) as f:
        logged = json.loads(f.read())
    if logged != payload:
        failures.append("the input log must hold the claude request's payload")


def check_a_subagent_request_writes_the_subagent_input_log(failures):
    server = _server()
    payload = _subagent_payload()
    server.handle_request({"kind": "subagent", "payload": payload})
    with open(_SUBAGENT_INPUT_LOG, encoding=_ENCODING) as f:
        logged = json.loads(f.read())
    if logged != payload:
        failures.append(
            "the subagent input log must hold the subagent request's payload"
        )


def check_a_timed_render_records_its_duration(failures):
    previous_timing_env = os.environ.get("STATUSLINE_RENDER_TIMING")
    os.environ["STATUSLINE_RENDER_TIMING"] = "1"
    try:
        server = _server()
        server.handle_request({"kind": "claude", "payload": _claude_payload()})
        recorded = read_previous(_SESSION_ID, _STATE_DIR)
        if recorded is None:
            failures.append("a timed claude render must record a duration")
            return
        last_ms, peak_ms = recorded
        if not isinstance(last_ms, float) or not isinstance(peak_ms, float):
            failures.append(f"a recorded duration must be numeric: {recorded}")
    finally:
        if previous_timing_env is None:
            del os.environ["STATUSLINE_RENDER_TIMING"]
        else:
            os.environ["STATUSLINE_RENDER_TIMING"] = previous_timing_env


def check_a_failing_input_log_write_does_not_change_the_reply(failures):
    """Timing forced off for this one: with it on, the reply legitimately
    changes between calls anyway (format_render_suffix embeds the PREVIOUS
    call's measured duration), which would make this check indistinguishable
    from the thing it is trying to prove. The spinner is pinned for the same
    reason: render_claude_statusline reads it from the wall clock at 4Hz
    (base.spinner_frame) rather than from the injected clock the rest of the
    render is driven by, so two renders more than 250ms apart animate to
    different glyphs. That gap is ordinary on a loaded CI runner, and it red
    both unit-test jobs at once in run 55586. Comparing two calls with the
    same payload only isolates the safe_write failure when nothing else about
    the reply can drift between them."""
    previous_timing_env = os.environ.get("STATUSLINE_RENDER_TIMING")
    os.environ["STATUSLINE_RENDER_TIMING"] = "0"
    original_spinner_frame = render_claude.spinner_frame
    render_claude.spinner_frame = lambda: SPINNER_FRAMES[0]
    try:
        server = _server()
        payload = _claude_payload()
        baseline = server.handle_request({"kind": "claude", "payload": payload})

        def _raise(path, text):
            del path, text
            raise OSError("disk is full")

        original = server_render.safe_write
        server_render.safe_write = _raise
        try:
            reply = server.handle_request({"kind": "claude", "payload": payload})
        finally:
            server_render.safe_write = original
        if reply != baseline:
            failures.append("a failing input log write must not change the reply")
    finally:
        render_claude.spinner_frame = original_spinner_frame
        if previous_timing_env is None:
            del os.environ["STATUSLINE_RENDER_TIMING"]
        else:
            os.environ["STATUSLINE_RENDER_TIMING"] = previous_timing_env


def check_a_render_replies_without_waiting_for_quota_capture(failures):
    """The quota sample append is blocked on an event, so the render can only
    reply if capture runs off the receive path. Synchronization is by event,
    never by elapsed time: the guard only bounds a hang."""
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocked_append(log_path, line):
        del log_path, line
        entered.set()
        release.wait(_HANG_GUARD_SECONDS)
        finished.set()

    pool = WorkerPool(size=1, error_logger=lambda error: failures.append(repr(error)))
    server = _server(pool=pool)
    payload = _claude_payload()
    payload["rate_limits"] = {"five_hour": {"used_percentage": 10, "resets_at": 1}}
    original_append = utilization_log._append_line
    utilization_log._append_line = blocked_append
    pool.start()
    try:
        reply = server.handle_request({"kind": "claude", "payload": payload})
        replied_before_capture_finished = not finished.is_set()
        if not replied_before_capture_finished:
            failures.append("a render must reply before quota capture completes")
        if not reply:
            failures.append("the render must still produce a reply")
        if not entered.wait(_HANG_GUARD_SECONDS):
            failures.append("the due quota sample must reach the worker pool")
    finally:
        release.set()
        pool.stop()
        server.stop_refresh_sink()
        utilization_log._append_line = original_append
    if not finished.is_set():
        failures.append("the worker must complete the capture once released")


def check_a_huge_integer_reading_does_not_cost_the_reply_or_its_siblings(failures):
    """A decoded integer too large for a float must not raise on the receive
    loop, and the ordinary sibling windows must still be logged."""
    pool = WorkerPool(size=1, error_logger=lambda error: failures.append(repr(error)))
    server = _server(pool=pool)
    payload = _claude_payload()
    payload["rate_limits"] = {
        "extra": {"used_percentage": 10**400, "resets_at": 2},
        "five_hour": {"used_percentage": 10, "resets_at": 1},
        "seven_day": {"used_percentage": 20, "resets_at": 3},
    }
    log_path = os.path.join(utilization_log.app_dir(), utilization_log.LOG_FILE_NAME)
    if os.path.exists(log_path):
        os.remove(log_path)
    state_path = os.path.join(
        utilization_log.app_dir(), utilization_log.STATE_FILE_NAME
    )
    if os.path.exists(state_path):
        os.remove(state_path)
    pool.start()
    try:
        reply = server.handle_request({"kind": "claude", "payload": payload})
    finally:
        pool.stop()
        server.stop_refresh_sink()
    if not reply:
        failures.append("a huge integer reading must not cost the render its reply")
    rows = []
    if os.path.exists(log_path):
        with open(log_path, encoding=_ENCODING) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    saved = {row["window"]: row["used_percentage"] for row in rows}
    if saved != {"five_hour": 10, "extra": 10**400, "seven_day": 20}:
        failures.append(f"the sibling rows must be saved exactly: {saved}")


def check(failures):
    check_a_claude_request_writes_the_input_log(failures)
    check_a_subagent_request_writes_the_subagent_input_log(failures)
    check_a_timed_render_records_its_duration(failures)
    check_a_failing_input_log_write_does_not_change_the_reply(failures)
    check_a_render_replies_without_waiting_for_quota_capture(failures)
    check_a_huge_integer_reading_does_not_cost_the_reply_or_its_siblings(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: server side effects verified")


if __name__ == "__main__":
    main()

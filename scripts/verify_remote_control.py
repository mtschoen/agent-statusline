"""Verify the Remote Control indicator that leads line 3.

Claude Code sets CLAUDE_CODE_BRIDGE_SESSION_ID in its subprocesses only while
the session has an active Remote Control connection. The thin client is the
process that sees it, so it forwards a boolean in the payload, and the render
in the resident server draws one of two same-width forms.

Run from anywhere; imports from agent-statusline by path.
"""

import os
import sys
import tempfile

# The scripts directory, so the server suites next door are importable.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from verify_server_protocol import (
    _CLIENT,
    _client_environment,
    _run_with_payload,
    _running_server,
)
from verify_server_requests import _claude_payload

# Only now the repository root: the suites above install the temporary HOME.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from statusline_lib.compact import visible_width
from statusline_lib.remote_control import format_remote_control
from statusline_lib.render_claude import render_claude_statusline

_VARIABLE = "CLAUDE_CODE_BRIDGE_SESSION_ID"
_NOW = 1_700_000_000.0
_ON = "\u25cf rc"
_OFF = "\u25cb rc"


def _walk():
    names = (
        "read write input output read_cost write_cost input_cost output_cost"
        " ttl_evictions ttl_wasted cost parent_cost subagent_cost user_prompts"
        " assistant_turns"
    )
    return dict.fromkeys(names.split(), 0)


def _line3(payload):
    """Line 3 of a render with no timing, exhaustion clock, teammates or beacon."""
    with tempfile.TemporaryDirectory() as state:
        rendered = render_claude_statusline(
            payload, payload["cwd"], _walk(), _NOW, state_directory=state
        )
    lines = rendered.split("\n")
    return lines[2] if len(lines) > 2 else ""


def check_line3_shows_each_state_with_nothing_else_on_it(failures):
    for connected, expected in ((True, _ON), (False, _OFF)):
        line3 = _line3({**_claude_payload(), "remote_control": connected})
        if expected not in line3:
            failures.append(f"remote_control={connected}: line 3 was {line3!r}")


def check_the_indicator_leads_line3(failures):
    payload = {**_claude_payload(), "cost": {"total_duration_ms": 90_000}}
    line3 = _line3({**payload, "remote_control": True})
    if not line3.startswith(format_remote_control(True) + "  \u00b7  "):
        failures.append(f"indicator must come first on line 3: {line3!r}")


def check_both_forms_have_the_same_width(failures):
    widths = {visible_width(format_remote_control(state)) for state in (True, False)}
    if widths != {len(_ON)}:
        failures.append(f"the two forms must not shift the line: widths {widths}")


def check_antigravity_has_no_indicator(failures):
    line3 = _line3({**_claude_payload(), "product": "antigravity"})
    if _ON in line3 or _OFF in line3:
        failures.append(f"Antigravity has no Remote Control: {line3!r}")


def _forwarded_state(failures, value):
    """The payload's `remote_control` as the real client put it on the wire
    with the variable set to `value`, or removed when `value` is None."""
    environment = _client_environment()
    environment.pop(_VARIABLE, None)
    if value is not None:
        environment[_VARIABLE] = value
    recorded = []
    with _running_server(failures, reply="fixed") as context:
        original = context.server.handle_request

        def handle_request(request):
            recorded.append(request)
            return original(request)

        context.server.handle_request = handle_request
        _run_with_payload(
            [sys.executable, _CLIENT, "--kind", "claude"],
            _claude_payload(),
            environment,
        )
    return recorded[0]["payload"].get("remote_control") if recorded else "nothing sent"


def check_the_client_forwards_the_connection_state(failures):
    for value, expected in (("session_fixture", True), ("", False), (None, False)):
        forwarded = _forwarded_state(failures, value)
        if forwarded is not expected:
            failures.append(
                f"{_VARIABLE}={value!r} forwarded {forwarded!r}, expected {expected}"
            )


def main():
    failures = []
    check_line3_shows_each_state_with_nothing_else_on_it(failures)
    check_the_indicator_leads_line3(failures)
    check_both_forms_have_the_same_width(failures)
    check_antigravity_has_no_indicator(failures)
    check_the_client_forwards_the_connection_state(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Remote Control indicator verified")


if __name__ == "__main__":
    main()

"""Verify the progress-beacon UserPromptSubmit hook (prompt-reminder.sh) skips
harness-generated prompts (Monitor/task notifications, teammate messages) and
still reminds on owner-typed prompts.

The hook runs under ``bash`` with stdin JSON and a PATH that contains no
``agent-walker``, so the no-live-beacon fallback (emit the reminder) applies.
A second set of cases puts a stub ``agent-walker`` first on PATH that reports a
live beacon, either at once or only after outlasting the hook's lookup bound,
and checks the bounded lookup degrades to the reminder instead of waiting.
Without GNU timeout, only the fast and slow lookup cases are skipped.
Skips cleanly (exit 0) when ``bash`` or ``jq`` is not installed.

Run from anywhere; locates the hook relative to this file.
"""

import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from statusline_lib.process_safe import ProcessTimeout, run_captured

HOOK = os.path.join(REPO, "skills", "progress-beacon", "hooks", "prompt-reminder.sh")
REMINDER_MARKER = "progress-beacon reminder"
SESSION_ID = "abc123"


# Longer than the hook's two-second lookup bound, so a stub that sleeps this
# long only gets its live beacon through when the lookup is unbounded.
SLOW_LOOKUP_SECONDS = "5"

STUB_WALKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$WALKER_STUB_LOG"
printf '%s' '{"beacon":{"kind":'
sleep "$WALKER_STUB_DELAY"
printf '%s\\n' '"report"}}'
"""

# Windows' timeout.exe can exit zero while rejecting GNU arguments. A Bash
# startup function avoids depending on the host's executable-extension lookup.
STUB_INCOMPATIBLE_TIMER = """timeout() {
printf '%s\\n' 'ERROR: Invalid syntax. Default option is not allowed more than one time.'
return 0
}
"""

# Put the match before more output than the old grep pipeline can buffer.
STUB_VERBOSE_GNU_TIMER = """timeout() {
if [[ "$1" == --version ]]; then
    printf '%s\\n' 'timeout (GNU coreutils) 9.4'
    printf '%0262144d\\n' 0
else
    shift
    "$@"
fi
}
"""

STUB_FAILING_GNU_TIMER = """timeout() {
if [[ "$1" == --version ]]; then
    printf '%s\\n' 'timeout (GNU coreutils) error'
    return 1
fi
shift
"$@"
}
"""


def run_hook(payload, bash, path_dir, payload_dir, extra_environment=None):
    """Run the hook with *payload* as stdin JSON.

    ``run_captured`` gives the child no stdin, so the payload goes through a
    file that a wrapper shell redirects into the hook. Its timeout is only a
    watchdog for a wedged hook, not part of any assertion.
    """
    payload_path = os.path.join(payload_dir, "payload.json")
    with open(payload_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    environment = dict(os.environ)
    environment["PATH"] = path_dir
    environment.update(extra_environment or {})
    result = run_captured(
        [bash, "-c", 'bash "$1" < "$2"', "wrapper", HOOK, payload_path],
        timeout=60,
        env=environment,
    )
    if result.returncode != 0:
        raise RuntimeError(f"hook exited {result.returncode}: {result.stderr}")
    return json.loads(result.stdout)


def hook_specific_output(output):
    """The hook's hookSpecificOutput object, or an empty dict without one."""
    specific = output.get("hookSpecificOutput")
    return specific if isinstance(specific, dict) else {}


def reminded(output):
    context = hook_specific_output(output).get("additionalContext", "")
    return REMINDER_MARKER in context


def write_executable(directory, name, content):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    os.chmod(path, 0o755)


def walker_lookup_cases(payload_dir):
    write_executable(payload_dir, "incompatible-timer-env", STUB_INCOMPATIBLE_TIMER)
    write_executable(payload_dir, "verbose-gnu-timer-env", STUB_VERBOSE_GNU_TIMER)
    write_executable(payload_dir, "failing-gnu-timer-env", STUB_FAILING_GNU_TIMER)
    owner_prompt = {"session_id": SESSION_ID, "prompt": "why is the build red"}
    return [
        ("fast live beacon suppresses", owner_prompt, "0", False, True, None),
        (
            "slow lookup degrades to reminder",
            owner_prompt,
            SLOW_LOOKUP_SECONDS,
            True,
            True,
            None,
        ),
        (
            "generated prompt skips lookup",
            {"session_id": SESSION_ID, "prompt": "<task-notification> x"},
            "0",
            False,
            False,
            None,
        ),
        (
            "incompatible timer skips lookup and reminds",
            owner_prompt,
            "0",
            True,
            False,
            os.path.join(payload_dir, "incompatible-timer-env"),
        ),
        (
            "verbose GNU timer still allows lookup (issue 297)",
            owner_prompt,
            "0",
            False,
            True,
            os.path.join(payload_dir, "verbose-gnu-timer-env"),
        ),
        (
            "failing GNU timer skips lookup and reminds",
            owner_prompt,
            "0",
            True,
            False,
            os.path.join(payload_dir, "failing-gnu-timer-env"),
        ),
    ]


def check_walker_lookup(bash, path_dir, payload_dir):
    """Drive the hook against a stub agent-walker; return failure strings."""
    stub_dir = os.path.join(payload_dir, "stub-bin")
    os.makedirs(stub_dir)
    write_executable(stub_dir, "agent-walker", STUB_WALKER)
    stub_path = os.pathsep.join([stub_dir, path_dir])
    # Probe with the same Bash and PATH as the hook, including on Git Bash.
    timer_probe = run_captured(
        [
            bash,
            "-c",
            'set -o pipefail; timeout_version="$(timeout --version 2>/dev/null)"'
            " && [[ \"$timeout_version\" == *'GNU coreutils'* ]]",
        ],
        timeout=60,
        env={**os.environ, "PATH": stub_path},
    )
    failures = []
    for (
        name,
        payload,
        delay,
        expect_reminder,
        expect_lookup,
        timer_env,
    ) in walker_lookup_cases(payload_dir):
        if expect_lookup and timer_env is None and timer_probe.returncode != 0:
            print(f"SKIP: {name} (GNU timeout not available)")
            continue
        log_path = os.path.join(payload_dir, "walker-calls.log")
        if os.path.exists(log_path):
            os.remove(log_path)
        environment = {"WALKER_STUB_LOG": log_path, "WALKER_STUB_DELAY": delay}
        if timer_env is not None:
            environment["BASH_ENV"] = timer_env
        try:
            output = run_hook(
                payload,
                bash,
                stub_path,
                payload_dir,
                environment,
            )
        except (RuntimeError, ValueError, ProcessTimeout) as error:
            failures.append(f"{name}: {error}")
            continue
        calls = ""
        if os.path.exists(log_path):
            with open(log_path, encoding="utf-8") as handle:
                calls = handle.read()
        expected_call = f"beacons-latest --session-id {SESSION_ID}"
        if expect_lookup and expected_call not in calls:
            failures.append(f"{name}: stub was not called as {expected_call!r}")
        if not expect_lookup and calls:
            failures.append(f"{name}: lookup must not run, stub saw {calls!r}")
        if reminded(output) != expect_reminder:
            failures.append(
                f"{name}: expected reminder={expect_reminder}, got {output}"
            )
        if expect_reminder:
            event = hook_specific_output(output).get("hookEventName")
            if event != "UserPromptSubmit":
                failures.append(f"{name}: hookEventName was {event!r}")
    return failures


def main():
    bash = shutil.which("bash")
    jq = shutil.which("jq")
    if not bash or not jq:
        print("SKIP: bash and jq are required")
        return
    # The current PATH minus every directory that provides agent-walker, so the
    # walker lookup fails and the no-live-beacon fallback (reminder) applies.
    kept = [
        entry
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry and not shutil.which("agent-walker", path=entry)
    ]
    path_dir = os.pathsep.join(kept)
    if shutil.which("agent-walker", path=path_dir):
        print("SKIP: agent-walker cannot be removed from PATH")
        return
    cases = [
        (
            "owner prompt reminds",
            {"session_id": SESSION_ID, "prompt": "why is the build red"},
            True,
        ),
        (
            "task notification skipped",
            {
                "session_id": SESSION_ID,
                "prompt": "<task-notification> <task-id>x</task-id> <summary>Monitor event: build finished</summary>",
            },
            False,
        ),
        (
            "teammate message skipped",
            {
                "session_id": SESSION_ID,
                "prompt": 'Another Claude session sent a message: <teammate-message from="x">hi</teammate-message>',
            },
            False,
        ),
        (
            "leading whitespace still skipped",
            {
                "session_id": SESSION_ID,
                "prompt": "  \n\t<task-notification> <task-id>x</task-id>",
            },
            False,
        ),
        ("missing prompt key reminds", {"session_id": SESSION_ID}, True),
        ("empty prompt reminds", {"session_id": SESSION_ID, "prompt": ""}, True),
        (
            "prefix only at start reminds",
            {"session_id": SESSION_ID, "prompt": "what does <task-notification> mean"},
            True,
        ),
    ]
    failures = []
    payload_dir = tempfile.mkdtemp()
    for name, payload, expect_reminder in cases:
        try:
            output = run_hook(payload, bash, path_dir, payload_dir)
        except (RuntimeError, ValueError, ProcessTimeout) as error:
            failures.append(f"{name}: {error}")
            continue
        if reminded(output) != expect_reminder:
            failures.append(
                f"{name}: expected reminder={expect_reminder}, got {output}"
            )
        if not expect_reminder and "hookSpecificOutput" in output:
            failures.append(f"{name}: skipped prompt must not carry hookSpecificOutput")
    failures.extend(check_walker_lookup(bash, path_dir, payload_dir))
    shutil.rmtree(payload_dir, ignore_errors=True)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: prompt-reminder checks passed")


if __name__ == "__main__":
    main()

"""Verify statusline_lib/claude_mod_install.py mod registration."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from statusline_lib.claude_mod_install import (
    COMMAND_TIMEOUT_SECONDS,
    parse_claude_version,
    register_agent_row_mod,
)
from statusline_lib.process_safe import ProcessResult, ProcessTimeout

ROOT = os.path.join(os.sep, "checkout")
FAILED = (False, "agent rows: subagentStatusLine (mod registration failed)")


def ok(stdout=""):
    return ProcessResult(0, stdout, "")


def bad():
    return ProcessResult(1, "", "boom")


def register(script, *, dry_run=False, found=True, environment=None):
    calls = []
    answers = list(script)

    def run(command, **kwargs):
        calls.append((command, kwargs))
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def which(name):
        return "claude-path" if found else None

    result = register_agent_row_mod(
        ROOT,
        dry_run=dry_run,
        run=run,
        which=which,
        environment={} if environment is None else environment,
    )
    return result, calls


def check_parse(failures):
    cases = [
        ("2.1.326 (Claude Code)", (2, 1, 326)),
        ("2.2.0", (2, 2, 0)),
        ("", None),
        ("Claude Code", None),
        ("2.1", None),
    ]
    for text, expected in cases:
        got = parse_claude_version(text)
        if got != expected:
            failures.append(f"parse {text!r}: {got!r} != {expected!r}")


def check_outcomes(failures):
    cases = {
        "not found": (
            register([], found=False)[0],
            (False, "agent rows: subagentStatusLine (claude not found on PATH)"),
        ),
        "version failed": (
            register([bad()])[0],
            (False, "agent rows: subagentStatusLine (could not read claude --version)"),
        ),
        "version unparseable": (
            register([ok("garbage")])[0],
            (False, "agent rows: subagentStatusLine (could not read claude --version)"),
        ),
        "version raises": (
            register([OSError("x")])[0],
            (False, "agent rows: subagentStatusLine (could not read claude --version)"),
        ),
        "below floor": (
            register([ok("2.1.300 (Claude Code)")])[0],
            (
                False,
                "agent rows: subagentStatusLine (Claude Code 2.1.300 is below 2.1.326)",
            ),
        ),
        "dry run": (
            register([ok("2.1.326")], dry_run=True)[0],
            (True, "agent rows: mod agent-statusline-rows (dry run, not registered)"),
        ),
        "registered": (
            register([ok("3.0.0"), ok(), ok()])[0],
            (True, "agent rows: mod agent-statusline-rows"),
        ),
        "install fails": (register([ok("2.1.326"), ok(), bad()])[0], FAILED),
        "install times out": (
            register([ok("2.1.326"), ok(), ProcessTimeout(["x"], 1.0)])[0],
            FAILED,
        ),
        "marketplace raises": (register([ok("2.1.326"), OSError("x")])[0], FAILED),
    }
    for name, (got, expected) in cases.items():
        if got != expected:
            failures.append(f"{name}: {got!r} != {expected!r}")


def check_commands(failures):
    _, calls = register([ok("2.1.326 (Claude Code)"), ok(), ok()])
    expected = [
        ["claude-path", "--version"],
        [
            "claude-path",
            "plugin",
            "marketplace",
            "add",
            os.path.join(ROOT, "claude-mod"),
        ],
        ["claude-path", "plugin", "install", "agent-statusline-rows@agent-statusline"],
    ]
    if [command for command, _ in calls] != expected:
        failures.append(f"registered commands: {[c for c, _ in calls]!r}")
    for command, kwargs in calls:
        if (
            kwargs.get("timeout") != COMMAND_TIMEOUT_SECONDS
            or COMMAND_TIMEOUT_SECONDS != 60.0
        ):
            failures.append(f"timeout missing on {command!r}: {kwargs!r}")
    _, dry_calls = register([ok("2.1.326")], dry_run=True)
    if len(dry_calls) != 1 or dry_calls[0][0][1:] != ["--version"]:
        failures.append(f"dry run commands: {dry_calls!r}")


def check_config_directory(failures):
    expected = (
        False,
        "agent rows: active CLAUDE_CONFIG_DIR unchanged; default settings only",
    )
    for value in (os.path.abspath("elsewhere/claude"), "~/.claude/"):
        got, calls = register(
            [ok("2.1.326"), ok(), ok()], environment={"CLAUDE_CONFIG_DIR": value}
        )
        if got != expected or calls:
            failures.append(f"unsupported config dir {value!r}: {got!r} {calls!r}")
    for value in (os.path.expanduser("~/.claude/"), ""):
        got, calls = register(
            [ok("2.1.326"), ok(), ok()], environment={"CLAUDE_CONFIG_DIR": value}
        )
        if got != (True, "agent rows: mod agent-statusline-rows") or len(calls) != 3:
            failures.append(f"config dir {value!r} should proceed: {got!r}")
    got, _ = register([ok("2.1.326"), ok(), ok()], environment={"OTHER": "x"})
    if got[0] is not True:
        failures.append(f"unset config dir should proceed: {got!r}")


def check_default_environment(failures):
    saved = os.environ.pop("CLAUDE_CONFIG_DIR", None)
    try:
        got = register_agent_row_mod(
            ROOT, dry_run=True, run=lambda *a, **k: ok("2.1.326"), which=lambda n: "c"
        )
    finally:
        if saved is not None:
            os.environ["CLAUDE_CONFIG_DIR"] = saved
    if got[0] is not True:
        failures.append(f"default environment should be os.environ: {got!r}")


def check_floor(failures):
    for version, supported in (("2.1.325", False), ("2.1.326", True), ("3.0.0", True)):
        got = register([ok(version)], dry_run=True)[0][0]
        if got != supported:
            failures.append(f"floor {version}: {got!r}")


def main():
    failures = []
    for check in (
        check_parse,
        check_outcomes,
        check_commands,
        check_config_directory,
        check_default_environment,
        check_floor,
    ):
        check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("OK: claude mod registration checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

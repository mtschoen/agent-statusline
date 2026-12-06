"""Verify the installer registers agent rows as a Claude Code mod and drops
subagentStatusLine when that registration succeeded (Antigravity omits
subagentStatusLine too, rendering subagents inline on line 3 instead)."""

import contextlib
import io
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import installer as install
from scripts._install_stubs import fake_home, registration
from statusline_lib.claude_family_install import (
    describe_statusline_family,
    desired_statusline_entries,
    merge_statusline_family_settings,
    statusline_family_already_current,
)

_ENCODING = "utf-8"
_MARKER = "#managed-by:test"
_MAIN = 'py -3 "/repo/statusline.py"'
_SUBAGENT = 'py -3 "/repo/subagent_statusline.py"'
_NUDGE = f'py -3 "/repo/wrap_nudge.py" {_MARKER}'
_MOD_LINE = "agent rows: mod agent-statusline-rows"
_REGISTERED = (True, _MOD_LINE)


def _stale_settings():
    statusline, subagent = desired_statusline_entries(_MAIN, _SUBAGENT, 3)
    return {"statusLine": statusline, "subagentStatusLine": subagent, "keep": 1}


def _check_merge_removes_subagent_key(failures):
    settings = _stale_settings()
    statusline = settings["statusLine"]
    merge_statusline_family_settings(settings, statusline, None, (_MARKER,), _NUDGE)
    if "subagentStatusLine" in settings:
        failures.append(f"merge should remove subagentStatusLine, got {settings!r}")
    if settings.get("statusLine") != statusline or settings.get("keep") != 1:
        failures.append(f"merge should keep other keys, got {settings!r}")


def _check_already_current_without_subagent_key(failures):
    settings = _stale_settings()
    statusline = settings["statusLine"]
    stale = dict(settings)
    merge_statusline_family_settings(settings, statusline, None, (_MARKER,), _NUDGE)
    if not statusline_family_already_current(
        settings, statusline, None, (_MARKER,), _NUDGE
    ):
        failures.append("settings without the key should be current")
    stale_hooks = dict(stale, hooks=settings["hooks"])
    if statusline_family_already_current(
        stale_hooks, statusline, None, (_MARKER,), _NUDGE
    ):
        failures.append("settings still holding the key should not be current")


def _check_describe_names_the_mod(failures):
    lines = describe_statusline_family(_MAIN, None, _NUDGE, "server cmd")
    if "  agent rows: mod agent-statusline-rows" not in lines:
        failures.append(f"description should name the mod, got {lines!r}")
    if any("subagentStatusLine" in line for line in lines):
        failures.append(f"description should not mention the key, got {lines!r}")


def _run_claude(dry_run=False):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = install._install_claude(REPO, dry_run=dry_run)
    return code, buffer.getvalue()


def _seed_settings(home):
    path = os.path.join(home, ".claude", "settings.json")
    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding=_ENCODING) as handle:
        json.dump(_stale_settings(), handle)
    return path


def _check_install_claude_with_mod(failures):
    with fake_home() as home, registration(_REGISTERED):
        path = _seed_settings(home)
        code, output = _run_claude()
        with open(path, encoding=_ENCODING) as handle:
            settings = json.load(handle)
        if code != 0:
            failures.append(f"install with the mod should return 0, got {code!r}")
        if "statusLine" not in settings or "subagentStatusLine" in settings:
            failures.append(f"mod install settings wrong: {settings!r}")
        if _MOD_LINE not in output:
            failures.append(f"registration line should be printed, got {output!r}")


def _check_install_claude_keeps_enabled_plugins(failures):
    with fake_home() as home:
        path = os.path.join(home, ".claude", "settings.json")

        def write_enabled_plugins(repository_root, *, dry_run, **_unused):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding=_ENCODING) as handle:
                json.dump({"enabledPlugins": {"mod@market": True}}, handle)
            return _REGISTERED

        original = install.register_agent_row_mod
        install.register_agent_row_mod = write_enabled_plugins
        try:
            _run_claude()
        finally:
            install.register_agent_row_mod = original
        with open(path, encoding=_ENCODING) as handle:
            settings = json.load(handle)
        if settings.get("enabledPlugins") != {"mod@market": True}:
            failures.append(f"enabledPlugins must survive the rewrite: {settings!r}")


def _check_install_claude_twice_converges(failures):
    with fake_home() as home, registration(_REGISTERED):
        _seed_settings(home)
        _run_claude()
        code, output = _run_claude()
        if code != 0 or "already current" not in output:
            failures.append(
                f"second run should be already current: {code!r} {output!r}"
            )


def _check_install_claude_keeps_key_without_mod(failures):
    unavailable = (False, "agent rows: subagentStatusLine (claude not found on PATH)")
    with fake_home() as home, registration(unavailable):
        path = _seed_settings(home)
        _run_claude()
        with open(path, encoding=_ENCODING) as handle:
            settings = json.load(handle)
        if "subagentStatusLine" not in settings:
            failures.append("failed registration should keep subagentStatusLine")


def _check_install_antigravity_keeps_subagent_key(failures):
    with fake_home() as home, registration(_REGISTERED):
        with contextlib.redirect_stdout(io.StringIO()):
            code = install._install_antigravity(REPO, dry_run=False)
        path = os.path.join(home, ".gemini", "antigravity-cli", "settings.json")
        with open(path, encoding=_ENCODING) as handle:
            settings = json.load(handle)
        if (
            code != 0
            or "subagentStatusLine" in settings
            or "statusLine" not in settings
        ):
            failures.append(
                f"antigravity should omit subagentStatusLine and write statusLine: {code!r} {settings!r}"
            )


def _run_antigravity(dry_run=False):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = install._install_antigravity(REPO, dry_run=dry_run)
    return code, buffer.getvalue()


def _run_claude_with_walker(walker, dry_run=False, run=_run_claude):
    import statusline_lib

    original = statusline_lib._find_walker_binary
    statusline_lib._find_walker_binary = lambda: walker
    try:
        return run(dry_run=dry_run)
    finally:
        statusline_lib._find_walker_binary = original


def _check_found_walker_gets_pace_hourly_guidance(failures):
    with fake_home() as home, registration(_REGISTERED):
        _seed_settings(home)
        for label in ("updated", "already current"):
            _code, output = _run_claude_with_walker("/fake/agent-walker")
            if label not in output:
                failures.append(f"expected a {label} report, got {output!r}")
            if "/fake/agent-walker" not in output or "pace-hourly" not in output:
                failures.append(
                    f"{label} install should give pace-hourly guidance: {output!r}"
                )
        _code, output = _run_claude_with_walker("/fake/agent-walker", dry_run=True)
        if "walker" in output:
            failures.append(f"dry-run output should not mention the walker: {output!r}")


def _check_antigravity_install_reports_walker(failures):
    with fake_home():
        for label in ("updated", "already current"):
            _code, output = _run_claude_with_walker(
                "/fake/agent-walker", run=_run_antigravity
            )
            if label not in output:
                failures.append(f"antigravity expected a {label} report: {output!r}")
            if "/fake/agent-walker" not in output or "pace-hourly" not in output:
                failures.append(
                    f"antigravity {label} install should report the walker: {output!r}"
                )
        _code, output = _run_claude_with_walker(
            "/fake/agent-walker", dry_run=True, run=_run_antigravity
        )
        if "walker" in output:
            failures.append(
                f"antigravity dry-run should not mention the walker: {output!r}"
            )


def check(failures):
    _check_antigravity_install_reports_walker(failures)
    _check_found_walker_gets_pace_hourly_guidance(failures)
    _check_merge_removes_subagent_key(failures)
    _check_already_current_without_subagent_key(failures)
    _check_describe_names_the_mod(failures)
    _check_install_claude_with_mod(failures)
    _check_install_claude_keeps_enabled_plugins(failures)
    _check_install_claude_twice_converges(failures)
    _check_install_claude_keeps_key_without_mod(failures)
    _check_install_antigravity_keeps_subagent_key(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print(
        "OK: the installer registers agent rows as a mod and drops subagentStatusLine"
    )


if __name__ == "__main__":
    main()

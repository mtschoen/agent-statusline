"""Antigravity CLI install helpers: pure dict-in/dict-out merge logic for
`~/.gemini/antigravity-cli/settings.json` (`statusLine`) and
`~/.gemini/config/hooks.json` (`agent-statusline` `SessionStart` +
`PreInvocation`).

Antigravity CLI reads `statusLine` from `~/.gemini/antigravity-cli/settings.json`
(with no `subagentStatusLine` or `hooks` keys) and reads lifecycle hooks from
`~/.gemini/config/hooks.json`, executing hook commands via `cmd /c` on Windows
and `sh -c` on Unix. Commands here therefore avoid PowerShell-only syntax such
as `; exit 0` or `#comment` suffixes; both Python entry points handle errors
internally, emit `{}` on stdout, and exit 0.
"""

import json
import os

from .claude_family_install import (
    missing_required_scripts,
    resident_server_script_targets,
)
from .nudge_install import _nudge_hook_absent, _nudge_markers, _remove_nudge_hook
from .platform_commands import _commands_for_platform
from .server_install import _find_server_hooks, _server_hook_markers

AGY_HOOK_GROUP_NAME = "agent-statusline"
AGY_HOOK_TIMEOUT_SECONDS = 5


def agy_config_paths(home_directory=None):
    """Return `(settings_path, hooks_path)` under `home_directory` (or `~`)."""
    home = home_directory or os.path.expanduser("~")
    settings_path = os.path.join(home, ".gemini", "antigravity-cli", "settings.json")
    hooks_path = os.path.join(home, ".gemini", "config", "hooks.json")
    return settings_path, hooks_path


def agy_install_commands(repo):
    """Return `(main_target, nudge_target, main_command, server_command, nudge_command)`."""
    main_target, _subagent_target, main_command, _subagent_command = (
        _commands_for_platform(repo, platform="antigravity")
    )
    nudge_target = f"{repo}/wrap_nudge.py"
    client_target = f"{repo}/statusline_client.py"
    launcher = "py -3" if os.name == "nt" else "python3"
    server_command = f'{launcher} "{client_target}" --ensure-server --statusline-platform antigravity'
    nudge_command = f'{launcher} "{nudge_target}" --statusline-platform antigravity'
    return main_target, nudge_target, main_command, server_command, nudge_command


def desired_agy_statusline(main_command):
    return {"type": "command", "command": main_command}


def desired_agy_hooks_group(server_command, nudge_command, existing_group=None):
    group = {}
    if isinstance(existing_group, dict) and isinstance(
        existing_group.get("enabled"), bool
    ):
        group["enabled"] = existing_group["enabled"]
    group["SessionStart"] = [
        {
            "type": "command",
            "command": server_command,
            "timeout": AGY_HOOK_TIMEOUT_SECONDS,
        }
    ]
    group["PreInvocation"] = [
        {
            "type": "command",
            "command": nudge_command,
            "timeout": AGY_HOOK_TIMEOUT_SECONDS,
        }
    ]
    return group


def _legacy_hooks_absent(settings, nudge_target, client_target):
    nudge_ok = _nudge_hook_absent(settings, _nudge_markers(nudge_target))
    server_ok = not _find_server_hooks(settings, _server_hook_markers(client_target))
    return nudge_ok and server_ok


def _remove_legacy_settings_hooks(settings, nudge_target, client_target):
    _remove_nudge_hook(settings, _nudge_markers(nudge_target))
    server_matches = _find_server_hooks(settings, _server_hook_markers(client_target))
    for group, hook in server_matches:
        group["hooks"].remove(hook)
    emptied_ids = {id(group) for group, _ in server_matches if not group.get("hooks")}
    if emptied_ids and "SessionStart" in (settings.get("hooks") or {}):
        groups = settings["hooks"]["SessionStart"]
        groups[:] = [group for group in groups if id(group) not in emptied_ids]
    hooks_dict = settings.get("hooks")
    if isinstance(hooks_dict, dict):
        for event_name in list(hooks_dict):
            if not hooks_dict[event_name]:
                del hooks_dict[event_name]
        if not hooks_dict:
            settings.pop("hooks", None)


def agy_install_already_current(
    settings, hooks_config, repo, main_command, server_command, nudge_command
):
    """True iff both `settings.json` and `hooks.json` match desired state and
    carry no legacy `subagentStatusLine` or `settings.json` hook leftovers."""
    nudge_target = f"{repo}/wrap_nudge.py"
    client_target = f"{repo}/statusline_client.py"
    existing_group = (
        hooks_config.get(AGY_HOOK_GROUP_NAME)
        if isinstance(hooks_config, dict)
        else None
    )
    return (
        settings.get("statusLine") == desired_agy_statusline(main_command)
        and "subagentStatusLine" not in settings
        and _legacy_hooks_absent(settings, nudge_target, client_target)
        and isinstance(hooks_config, dict)
        and existing_group
        == desired_agy_hooks_group(
            server_command, nudge_command, existing_group=existing_group
        )
    )


def merge_agy_install(
    settings, hooks_config, repo, main_command, server_command, nudge_command
):
    """Mutate `settings` and `hooks_config` in place for Antigravity CLI."""
    nudge_target = f"{repo}/wrap_nudge.py"
    client_target = f"{repo}/statusline_client.py"
    settings["statusLine"] = desired_agy_statusline(main_command)
    settings.pop("subagentStatusLine", None)
    _remove_legacy_settings_hooks(settings, nudge_target, client_target)
    existing_group = hooks_config.get(AGY_HOOK_GROUP_NAME)
    hooks_config[AGY_HOOK_GROUP_NAME] = desired_agy_hooks_group(
        server_command, nudge_command, existing_group=existing_group
    )


def describe_agy_install(main_command, nudge_command, server_command):
    """Human-readable summary lines for Antigravity CLI install reports."""
    return (
        f"  statusLine:         {main_command}",
        f"  SessionStart:       {server_command}",
        f"  PreInvocation:      {nudge_command}",
    )


def plan_agy_install(repo, load_checked, dry_run):
    """Prepare the Antigravity CLI install action without printing or writing.
    Returns `(exit_code, error_lines, stdout_lines, writes)`."""
    main_target, nudge_target, main_command, server_command, nudge_command = (
        agy_install_commands(repo)
    )
    missing = missing_required_scripts(
        main_target, nudge_target, *resident_server_script_targets(repo)
    )
    if missing:
        return (
            1,
            (
                f"error: expected file not found: {missing[0]}",
                "  (is --repo pointing at a complete checkout?)",
            ),
            (),
            (),
        )
    settings_path, hooks_path = agy_config_paths()
    settings, problem = load_checked(settings_path)
    if problem:
        return 1, (problem,), (), ()
    hooks_config, hooks_problem = load_checked(hooks_path)
    if hooks_problem:
        return 1, (hooks_problem,), (), ()
    description = describe_agy_install(main_command, nudge_command, server_command)
    if agy_install_already_current(
        settings, hooks_config, repo, main_command, server_command, nudge_command
    ):
        if dry_run:
            return (
                0,
                (),
                (
                    f"# {settings_path} and {hooks_path} already current -- nothing to write",
                ),
                (),
            )
        return (
            0,
            (),
            (
                f"already current: {settings_path}, {hooks_path}",
                *description,
                "Nothing to do.",
            ),
            (),
        )
    merge_agy_install(
        settings, hooks_config, repo, main_command, server_command, nudge_command
    )
    if dry_run:
        return (
            0,
            (),
            (
                f"# would write to {settings_path}\n{json.dumps(settings, indent=2)}",
                f"# would write to {hooks_path}\n{json.dumps(hooks_config, indent=2)}",
            ),
            (),
        )
    return (
        0,
        (),
        (
            f"updated {settings_path} and {hooks_path}",
            *description,
            "Open a new Antigravity CLI session (or trigger a render) to pick it up.",
        ),
        ((settings_path, settings), (hooks_path, hooks_config)),
    )

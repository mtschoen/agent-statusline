"""Wire status-line settings for Claude, Codex, Qwen, Kimi, Antigravity, and Pi (retired).

Idempotent: re-running just refreshes each target's install strings; every
other key in settings files is preserved verbatim, and pre-existing extension
loader files are replaced only if needed. If all requested targets already match
what we'd write, it reports "already current" and exits without touching files.

Per-agent rows come from the Claude Code mod or from subagentStatusLine. The
nudge hook consumes the per-session occupancy file the statusline produces;
Antigravity installs it in the same pass while Claude Code removes any legacy
entry (the wrap mod owns the Claude Code nudge).

Platform support:
  --platform claude       (default) Installs settings.json in CLAUDE_CONFIG_DIR (empty: cwd; unset: ~/.claude)
  --platform qwen         Installs to ~/.qwen/settings.json (ui.statusLine only)
  --platform both         Installs to both Claude and Qwen platforms
  --platform antigravity  Installs to ~/.gemini/antigravity-cli/settings.json
  --platform pi           (retired) Installs Pi extension loader at ~/.pi/agent/extensions/agent-statusline/index.ts
  --platform codex        Installs a native preset to ~/.codex/config.toml
  --platform kimi         Installs [status_line] command to ~/.kimi-code/tui.toml

Usage (typically via the install.sh / install.bat wrappers, which run
install.py -- a thin version-checking entry point for this module):
    python install.py --repo /abs/path/to/repo [--platform claude|codex|qwen|both|antigravity|pi|kimi] [--dry-run]
"""

import argparse
import json
import os
import sys

from statusline_lib import codex_install
from statusline_lib.agy_install import plan_agy_install
from statusline_lib.claude_family_install import (
    build_server_hook,
    describe_statusline_family,
    desired_statusline_entries,
    merge_statusline_family_settings,
    missing_required_scripts,
    resident_server_script_targets,
    statusline_family_already_current,
)
from statusline_lib.claude_mod_install import (
    claude_config_directory,
    register_agent_row_mod,
)
from statusline_lib.codex_install import codex_config_current, merge_codex_config
from statusline_lib.kimi_install import kimi_config_current, merge_kimi_config
from statusline_lib.nudge_install import _nudge_command, _nudge_markers
from statusline_lib.platform_commands import (
    STATUSLINE_REFRESH_SECONDS,
    _commands_for_platform,
    _kimi_command_for_platform,
    _kimi_space_path_warning,
    _pi_loader_contents,
    _pi_loader_path,
    _qwen_command_for_platform,
)
from statusline_lib.qwen_install import _merge_qwen_statusline, _qwen_settings_current
from statusline_lib.settings_io import (
    atomic_write_settings,
    atomic_write_text,
    load_settings,
)


def _load_text(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


def _parse_args():
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "--repo",
        required=True,
        help="Absolute path to the agent-statusline checkout",
    )
    parser.add_argument(
        "--platform",
        choices=["claude", "codex", "qwen", "both", "antigravity", "pi", "kimi"],
        default="claude",
        help="Which CLI to install for (default: claude; pi is retired)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned install changes and exit without writing",
    )
    return parser.parse_args()


def _report_walker():
    try:
        from statusline_lib import _find_walker_binary

        walker = _find_walker_binary()
    except ImportError:
        walker = None
    if walker:
        print(f"  walker (native):    {walker}")
        print(
            "                      hourly pace needs an agent-walker with the"
            " pace-hourly subcommand (newer than cpp/0.4.1); if the weekly"
            " needle is missing, update agent-walker: git pull, then run its"
            " install.sh (install.bat on Windows)"
        )
    else:
        print(
            "  walker (native):    not found -- hourly pace cannot refresh;"
            " progress beacons may go blank"
        )
        print(
            "                      install agent-walker (pace-hourly for pace,"
            " beacons-latest for beacons):"
            " clone it and run its install.sh (install.bat on Windows),"
        )
        print("                      or set AGENT_WALKER_BIN to an agent-walker binary")


def main():
    args = _parse_args()
    platform = args.platform

    # Forward slashes -- bash on Windows (Git Bash, MSYS) handles them and the
    # JSON value stays readable across platforms.
    repo = os.path.abspath(args.repo).replace("\\", "/")

    installers = (
        (platform in ("claude", "both"), _install_claude),
        (platform in ("qwen", "both"), _install_qwen),
        (platform == "antigravity", _install_antigravity),
        (platform == "pi", _install_pi),
    )
    for enabled, installer in installers:
        if enabled:
            result = installer(repo, args.dry_run)
            if result != 0:
                return result

    if platform in ("codex", "kimi"):
        result = _install_toml_platform(repo, args.dry_run, platform)
        if result != 0:
            return result

    return 0


def _install_toml_platform(repo, dry_run, platform):
    """Shared install flow for the TOML-config platforms: Codex's native
    footer preset and Kimi Code CLI's [status_line] command."""
    if platform == "kimi":
        target, command = _kimi_command_for_platform(repo)
        config_path = os.path.expanduser("~/.kimi-code/tui.toml")
        is_current = lambda text: kimi_config_current(text, command)
        merge = lambda text: merge_kimi_config(text, command)
        detail = f"  status_line.command: {command}"
        session_label = "Kimi Code"
    else:
        target = None
        config_path = os.path.expanduser("~/.codex/config.toml")
        is_current = codex_config_current
        merge = merge_codex_config
        detail = "  tui.status_line:    native Codex preset"
        session_label = "Codex CLI"
    if codex_install.tomllib is None:
        have = ".".join(str(part) for part in sys.version_info[:3])
        print(
            f"error: --platform {platform} needs Python 3.11+ (this is {have}); "
            "nothing was changed. Install it and run: "
            f'python3.11 "{repo}/install.py" --repo "{repo}" --platform {platform}',
            file=sys.stderr,
        )
        return 1
    if platform == "kimi" and (warning := _kimi_space_path_warning(target)):
        print(warning, file=sys.stderr)
    if target is not None and not os.path.exists(target):
        print(f"error: expected file not found: {target}", file=sys.stderr)
        print("  (is --repo pointing at a complete checkout?)", file=sys.stderr)
        return 1
    try:
        current = _load_text(config_path)
    except OSError as exc:
        # Unreadable config file: report the cause and abort rather than clobber it.
        print(f"error: could not read {config_path}: {exc}", file=sys.stderr)
        return 1
    try:
        if current is not None and is_current(current):
            if dry_run:
                print(f"# {config_path} already current -- nothing to write")
            else:
                print(f"already current: {config_path}\n{detail}\nNothing to do.")
            return 0
        merged = merge(current or "")
    except ValueError as exc:
        # Unmergeable config file: report the cause and abort rather than clobber it.
        print(
            f"error: could not merge {config_path}: {exc}\n"
            "  refusing to overwrite the existing config -- fix it first",
            file=sys.stderr,
        )
        return 1
    if dry_run:
        print(f"# would write to {config_path}")
        print(merged, end="")
        return 0
    atomic_write_text(config_path, merged)
    print(f"updated {config_path}\n{detail}")
    print(f"Open a new {session_label} session to pick it up.")
    return 0


def _install_pi(repo, dry_run):
    """Install Pi extension loader (retired) that mounts the statusline footer."""
    print(
        "warning: --platform pi (pi-extension/) is retired/inactive and no longer "
        "maintained",
        file=sys.stderr,
    )
    extension_path = _pi_loader_path()
    source = f"{repo}/pi-extension/index.ts"
    if not os.path.exists(source):
        print(f"error: expected file not found: {source}", file=sys.stderr)
        print("  (is --repo pointing at a complete checkout?)", file=sys.stderr)
        return 1
    desired = _pi_loader_contents(repo)
    if os.path.exists(extension_path) and not os.access(extension_path, os.R_OK):
        print(
            f"error: could not read {extension_path}: permission denied",
            file=sys.stderr,
        )
        return 1
    current = _load_text(extension_path)
    already_current = current is not None and current.strip() == desired.strip()
    if already_current:
        if dry_run:
            print(f"# {extension_path} already current -- nothing to write")
        else:
            print(f"already current: {extension_path}")
            print(f"  loader:             {desired.strip()}")
            print("Nothing to do.")
        return 0
    if dry_run:
        print(f"# would write to {extension_path}")
        print(desired)
        return 0
    atomic_write_text(extension_path, desired)
    print(f"updated {extension_path}")
    print(f"  loader:             {desired.strip()}")
    print("Open a new Pi session (or restart Pi) to pick it up.")
    return 0


def _load_settings_checked(settings_path):
    """(settings, None), or (None, message) so the caller aborts, never clobbers."""
    try:
        return load_settings(settings_path), None
    except (json.JSONDecodeError, ValueError) as e:
        return None, (
            f"error: could not parse {settings_path}: {e}\n"
            "  refusing to overwrite a malformed file; fix or move it"
        )
    except OSError as e:
        return None, f"error: could not read {settings_path}: {e}"


def _install_claude_family(
    repo,
    dry_run,
    platform,
    settings_path,
    session_label,
    on_installed=None,
    agent_rows_by_mod=False,
    register_nudge=True,
):
    """Install statusLine + ensure-server hook, plus the nudge hook when
    `register_nudge` (otherwise remove it), plus subagentStatusLine unless
    `agent_rows_by_mod`, for a Claude-settings.json platform (merge logic
    lives in statusline_lib.claude_family_install)."""
    main_target, subagent_target, main_command, subagent_command = (
        _commands_for_platform(repo, platform=platform)
    )
    nudge_target, nudge_command = _nudge_command(repo, platform=platform)
    nudge_markers = _nudge_markers(nudge_target)
    if not register_nudge:
        nudge_command = None
    server_command, server_markers = build_server_hook(repo, platform=platform)
    hook_args = (nudge_markers, nudge_command, server_markers, server_command)
    missing = missing_required_scripts(
        main_target,
        subagent_target,
        *([nudge_target] if register_nudge else []),
        *resident_server_script_targets(repo),
    )
    if missing:
        print(f"error: expected file not found: {missing[0]}", file=sys.stderr)
        print("  (is --repo pointing at a complete checkout?)", file=sys.stderr)
        return 1

    settings, problem = _load_settings_checked(settings_path)
    if problem:
        print(problem, file=sys.stderr)
        return 1

    desired_statusline, desired_subagent = desired_statusline_entries(
        main_command, subagent_command, STATUSLINE_REFRESH_SECONDS
    )
    if agent_rows_by_mod:
        desired_subagent = subagent_command = None
    already_current = statusline_family_already_current(
        settings, desired_statusline, desired_subagent, *hook_args
    )
    description = describe_statusline_family(
        main_command, subagent_command, nudge_command, server_command
    )

    if already_current:
        if dry_run:
            print(f"# {settings_path} already current -- nothing to write")
        else:
            _print_install_report(
                f"already current: {settings_path}", description, "Nothing to do."
            )
            if on_installed is not None:
                on_installed()
        return 0

    merge_statusline_family_settings(
        settings, desired_statusline, desired_subagent, *hook_args
    )

    if dry_run:
        print(f"# would write to {settings_path}\n{json.dumps(settings, indent=2)}")
        return 0

    atomic_write_settings(settings_path, settings)
    _print_install_report(f"updated {settings_path}", description)

    if on_installed is not None:
        on_installed()

    print(f"Open a new {session_label} session (or trigger a render) to pick it up.")
    return 0


def _install_claude(repo, dry_run):
    """Install the Claude Code statusline; agent rows via mod when it registers.
    The wrap mod owns the Claude Code nudge, so wrap_nudge.py is not registered."""
    # Register first: `claude plugin install` writes enabledPlugins into settings.json.
    by_mod, line = register_agent_row_mod(repo, dry_run=dry_run)
    print(line)
    return _install_claude_family(
        repo,
        dry_run,
        platform="claude",
        settings_path=os.path.join(
            claude_config_directory(os.environ), "settings.json"
        ),
        session_label="Claude Code",
        on_installed=_report_walker,
        agent_rows_by_mod=by_mod,
        register_nudge=False,
    )


def _install_qwen(repo, dry_run):
    """Install ui.statusLine for Qwen Code."""
    settings_path = os.path.expanduser("~/.qwen/settings.json")

    qwen_target, qwen_command = _qwen_command_for_platform(repo)

    if not os.path.exists(qwen_target):
        print(f"error: expected file not found: {qwen_target}", file=sys.stderr)
        print("  (is --repo pointing at a complete checkout?)", file=sys.stderr)
        return 1

    settings, problem = _load_settings_checked(settings_path)
    if problem:
        print(problem, file=sys.stderr)
        return 1

    already_current = _qwen_settings_current(settings, qwen_command)

    if already_current:
        if dry_run:
            print(f"# {settings_path} already current -- nothing to write")
        else:
            print(f"already current: {settings_path}")
            print(f"  ui.statusLine:      {qwen_command}")
            print("Nothing to do.")
        return 0

    _merge_qwen_statusline(settings, qwen_command)

    if dry_run:
        print(f"# would write to {settings_path}")
        print(json.dumps(settings, indent=2))
        return 0

    atomic_write_settings(settings_path, settings)
    print(f"updated {settings_path}")
    print(f"  ui.statusLine:      {qwen_command}")

    print("Open a new Qwen Code session (or trigger a render) to pick it up.")
    return 0


def _print_install_report(header, description, tail=None):
    print(header)
    for line in description:
        print(line)
    if tail:
        print(tail)


def _install_antigravity(repo, dry_run):
    """Install statusLine in ~/.gemini/antigravity-cli/settings.json and
    SessionStart + PreInvocation wrap-nudge hooks in ~/.gemini/config/hooks.json."""
    code, errors, output_lines, writes = plan_agy_install(
        repo, _load_settings_checked, dry_run
    )
    for line in errors:
        print(line, file=sys.stderr)
    for target_path, document in writes:
        atomic_write_settings(target_path, document)
    for line in output_lines:
        print(line)
    if code == 0 and not dry_run:
        _report_walker()
    return code


if __name__ == "__main__":
    sys.exit(main())

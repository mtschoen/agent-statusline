"""Register the agent row mod with Claude Code from this checkout.

Install-time only: runs the `claude` CLI, never part of the render path.
"""

from __future__ import annotations

import os
import re
import shutil

from statusline_lib.base import claude_directory
from statusline_lib.process_safe import ProcessTimeout, run_captured

MINIMUM_MOD_VERSION = (2, 1, 326)
MOD_NAME = "agent-statusline-rows"
MARKETPLACE_NAME = "agent-statusline"
MOD_DIRECTORY = "claude-mod"
COMMAND_TIMEOUT_SECONDS = 60.0

_VERSION_PATTERN = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)")
_FALLBACK = "agent rows: subagentStatusLine"


def parse_claude_version(text: str) -> tuple[int, int, int] | None:
    """The leading major.minor.patch of `claude --version` output, or None."""
    match = _VERSION_PATTERN.match(text)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _succeeds(run, command: list[str]):
    """The command's stdout when it exits zero, else None."""
    try:
        result = run(command, timeout=COMMAND_TIMEOUT_SECONDS)
    except (ProcessTimeout, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def claude_config_directory(environment) -> str:
    """The absolute, lexically normalized config directory Claude Code reads.

    An unset override selects the default profile; an empty one selects cwd.
    Dot-dot segments collapse textually (as the CLI does); symlinks are not
    resolved and a literal tilde is not expanded.
    """
    if environment.get("CLAUDE_CONFIG_DIR") == "":
        return os.path.abspath(".")
    return os.path.normpath(os.path.abspath(claude_directory(environment)))


def register_agent_row_mod(
    repository_root: str,
    *,
    dry_run: bool,
    run=run_captured,
    which=shutil.which,
    environment=None,
) -> tuple[bool, str]:
    """Register the mod; return (rows drawn by the mod, installer line)."""
    directory = claude_config_directory(
        os.environ if environment is None else environment
    )
    if os.path.normcase(os.path.abspath(directory)) != os.path.normcase(
        os.path.expanduser("~/.claude")
    ):
        return (
            False,
            "agent rows: mod registration skipped for CLAUDE_CONFIG_DIR; "
            "using subagentStatusLine",
        )
    claude = which("claude")
    if claude is None:
        return False, f"{_FALLBACK} (claude not found on PATH)"
    output = _succeeds(run, [claude, "--version"])
    version = None if output is None else parse_claude_version(output)
    if version is None:
        return False, f"{_FALLBACK} (could not read claude --version)"
    if version < MINIMUM_MOD_VERSION:
        found = ".".join(str(part) for part in version)
        floor = ".".join(str(part) for part in MINIMUM_MOD_VERSION)
        return False, f"{_FALLBACK} (Claude Code {found} is below {floor})"
    if dry_run:
        return True, f"agent rows: mod {MOD_NAME} (dry run, not registered)"
    marketplace = os.path.join(repository_root, MOD_DIRECTORY)
    commands = (
        [claude, "plugin", "marketplace", "add", marketplace],
        [claude, "plugin", "install", f"{MOD_NAME}@{MARKETPLACE_NAME}"],
    )
    for command in commands:
        if _succeeds(run, command) is None:
            return False, f"{_FALLBACK} (mod registration failed)"
    return True, f"agent rows: mod {MOD_NAME}"

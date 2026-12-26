"""The Remote Control indicator that leads Claude Code's line 3.

Always drawn, in two forms of equal width, so connecting or disconnecting
never shifts the rest of the line. statusline_client.py derives the state from
CLAUDE_CODE_BRIDGE_SESSION_ID, which Claude Code sets only while the session
has an active Remote Control connection.
"""

from __future__ import annotations

from .base import RESET

_CONNECTED_COLOR = "\x1b[38;5;108m"  # soft green
_OFF_COLOR = "\x1b[38;5;240m"  # ghosted grey


def format_remote_control(connected):
    """A filled dot when connected, a ghosted hollow one otherwise."""
    if connected:
        return f"{_CONNECTED_COLOR}\u25cf rc{RESET}"
    return f"{_OFF_COLOR}\u25cb rc{RESET}"

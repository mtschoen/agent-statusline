"""`statusline_ctl.py quota-reset`: repair a pool's mid-window reset time by hand.

Detection is per machine (quota_history.py), so a host that had no live session
when a counter was zeroed never records the reset. This command sets or clears
that time without hand-editing a state file the server rewrites.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from .quota_history import FABLE_POOL, WEEKLY_POOL, set_effective_start

_POOLS = {"weekly": WEEKLY_POOL, "fable": FABLE_POOL}
_USAGE = (
    "usage: statusline-ctl quota-reset set <weekly|fable> <time>\n"
    "       statusline-ctl quota-reset clear <weekly|fable>\n"
    "time: unix seconds, or ISO 8601 with an offset (2030-01-31T06:52:20Z)"
)


def _parse_iso(raw):
    """Unix seconds from an offset-carrying ISO 8601 string, else None. A time
    without an offset is refused: hosts differ in local time."""
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def _parse_time(raw):
    try:
        return float(raw)
    except ValueError:
        return _parse_iso(raw)


def _parse(args):
    """(pool name, start or None to clear), or None for a malformed command."""
    if len(args) == 2 and args[0] == "clear" and args[1] in _POOLS:
        return args[1], None
    if len(args) == 3 and args[0] == "set" and args[1] in _POOLS:
        start = _parse_time(args[2])
        if start is not None:
            return args[1], start
    return None


def run(args):
    """(exit code, message for the caller to print) of one command."""
    parsed = _parse(args)
    if parsed is None:
        return 2, _USAGE
    name, start = parsed
    error = set_effective_start(_POOLS[name], start, time.time())
    if error:
        return 1, f"error: {name}: {error}"
    if start is None:
        return 0, f"{name}: reset time cleared"
    stamp = datetime.fromtimestamp(start, timezone.utc).isoformat()
    return 0, f"{name}: reset time set to {start} ({stamp})"

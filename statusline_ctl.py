#!/usr/bin/env python3
"""statusline-ctl: live control of the agent-statusline status line.

Reads/writes ~/.claude/.statusline-prefs.json (the file the status line reads
fresh every render), so toggles take effect with NO Claude Code restart. This is
the source of truth; the /statusline skill is a thin natural-language wrapper
over this CLI.

Usage:
  statusline-ctl list                 show every setting + its effective value
  statusline-ctl get   <key>          show one setting
  statusline-ctl set   <key> <value>  write a live override
  statusline-ctl reset <key>          drop the override (fall back to env/default)
  statusline-ctl path                 print the prefs file path
  statusline-ctl quota-reset set <weekly|fable> <time>
  statusline-ctl quota-reset clear <weekly|fable>
                                      repair a missed mid-window quota reset
                                      (unix seconds or ISO 8601 with offset)
  statusline-ctl server status         resident server pid, port, version, uptime
  statusline-ctl server stop           ask the resident server to shut down
  statusline-ctl server restart        stop it, then start a fresh one

Keys (friendly name -> what it controls):
  cost          on|off              show or hide every $ figure on line 2
  compact       off|auto|always     line-2 width shrinking
  target-rate   <$/min>|auto|off    the ->$ target: pin a number, derive it
                                     (weekly-sustainable for subs), or disable
  daily-budget  <$/day>|off         API-key daily budget (sets the needle)
  verbose-pace  on|off              numeric pace deltas instead of the glyph
  beacon        on|off              render the progress-beacon ETA column
  fable-quota   on|off              Anthropic Fable weekly quota pool display
  fable-quota-host <host[:port]>|off Quota dashboard host (REQUIRED; no default,
                                    unset means the fable field is off)
  qwen-quota-5h    <calls>|off      Qwen 5h rolling plan-quota limit
  qwen-quota-weekly <calls>|off     Qwen weekly plan-quota limit
  qwen-quota-anchor <5h_used>,<wk_used>
                    Qwen quota dashboard anchor (Model Studio console counts,
                    stamped now on write). Qwen-only keys live in ~/.qwen's
                    prefs: run with STATUSLINE_PLATFORM=qwen to reach them.

Precedence the status line applies: prefs file (this CLI) > settings.json env >
built-in default. `reset` removes the prefs entry so the env/default shows again.
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from statusline_lib.prefs import load_prefs, pref, prefs_path
from statusline_lib.process_safe import ProcessTimeout, run_captured
from statusline_lib.quota_reset_cli import run as run_quota_reset
from statusline_lib.server_control import (
    request_shutdown,
    request_status,
    wait_until_gone,
)
from statusline_lib.server_info import pid_is_alive, read_server_info, server_info_path

# The client's --ensure-server flag, invoked by `server restart` to start a
# replacement after stopping the running one. Same directory as this file.
_CLIENT_SCRIPT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "statusline_client.py"
)
_RESTART_TIMEOUT_SECONDS = 10.0


class _Setting:
    """One friendly key: the STATUSLINE_* var it writes, a normalizer that turns
    user input into a (stored_string, error) pair -- error is None on success,
    or a message string on bad input -- and an accepted-values blurb for help."""

    def __init__(self, env, normalize, values):
        self.env = env
        self.normalize = normalize
        self.values = values


def _onoff(true_val, false_val):
    """A normalizer for a two-state friendly toggle -> (stored string, error)."""

    def norm(raw):
        v = raw.strip().lower()
        if v in ("on", "true", "1", "yes"):
            return true_val, None
        if v in ("off", "false", "0", "no"):
            return false_val, None
        return None, "expected on|off"

    return norm


def _norm_compact(raw):
    v = raw.strip().lower()
    if v in ("off", "auto", "always"):
        return v, None
    return None, "expected off|auto|always"


def _parse_positive(raw, units):
    """Shared $/min and $/day parse: a positive float, returned as (repr, None),
    else (None, message)."""
    try:
        value = float(raw)
    except ValueError:
        return None, f"expected a {units} number or 'off'"
    if value <= 0:
        return None, "must be > 0 (use 'off' to disable)"
    return repr(value), None


def _norm_target_rate(raw):
    v = raw.strip().lower()
    if v == "auto":
        return "auto", None
    if v in ("off", "none"):
        return "0", None  # 0 disables the arrow + coloring in _resolve_target_rate
    return _parse_positive(v, "$/min")


def _norm_daily_budget(raw):
    v = raw.strip().lower()
    if v in ("off", "none"):
        return "0", None  # 0/<=0 -> None (disabled) in _daily_budget
    return _parse_positive(v, "$/day")


def _norm_quota_limit(raw):
    """A plan-quota call limit: positive integer, or off -> 0 (qwen_quota
    reads 0 as a hidden horizon)."""
    v = raw.strip().lower()
    if v in ("off", "none"):
        return "0", None
    try:
        value = int(v)
    except ValueError:
        return None, "expected a positive integer or 'off'"
    if value <= 0:
        return None, "must be > 0 (use 'off' to hide)"
    return str(value), None


def _norm_quota_anchor(raw):
    """`<5h_used>,<wk_used>` read off the Model Studio dashboard; stamped
    with the current time on write so qwen_quota can decay/layer local deltas
    against it."""
    match = re.match(r"^\s*(\d+)\s*,\s*(\d+)\s*$", raw)
    if not match:
        return None, "expected '<5h_used>,<wk_used>' (counts from the dashboard)"
    return f"{match.group(1)},{match.group(2)}@{int(time.time())}", None


def _norm_host(raw):
    v = raw.strip()
    if not v:
        return None, "expected a host or 'off'"
    return v, None


# cost on = SHOW => HIDE_COST "0"; cost off = HIDE => HIDE_COST "1".
SETTINGS = {
    "cost": _Setting("STATUSLINE_HIDE_COST", _onoff("0", "1"), "on|off"),
    "compact": _Setting("STATUSLINE_COMPACT", _norm_compact, "off|auto|always"),
    "target-rate": _Setting(
        "STATUSLINE_TARGET_RATE", _norm_target_rate, "<$/min>|auto|off"
    ),
    "daily-budget": _Setting(
        "STATUSLINE_DAILY_BUDGET", _norm_daily_budget, "<$/day>|off"
    ),
    "verbose-pace": _Setting("STATUSLINE_VERBOSE_PACE", _onoff("1", "0"), "on|off"),
    "beacon": _Setting("STATUSLINE_BEACON", _onoff("1", "0"), "on|off"),
    "utilization-log": _Setting(
        "STATUSLINE_UTILIZATION_LOG", _onoff("1", "0"), "on|off"
    ),
    "fable-quota": _Setting("STATUSLINE_FABLE_QUOTA", _onoff("1", "0"), "on|off"),
    "fable-quota-host": _Setting(
        "STATUSLINE_FABLE_QUOTA_HOST", _norm_host, "<host[:port]>|off"
    ),
    "qwen-quota-5h": _Setting(
        "STATUSLINE_QWEN_QUOTA_5H", _norm_quota_limit, "<calls>|off"
    ),
    "qwen-quota-weekly": _Setting(
        "STATUSLINE_QWEN_QUOTA_WEEKLY", _norm_quota_limit, "<calls>|off"
    ),
    "qwen-quota-anchor": _Setting(
        "STATUSLINE_QWEN_QUOTA_ANCHOR", _norm_quota_anchor, "<5h_used>,<wk_used>"
    ),
}


def _write_prefs(data):
    """Atomically write the prefs dict (temp file + os.replace)."""
    path = prefs_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def _effective(setting):
    """The status line's resolved string for one setting (prefs > env > unset)."""
    return pref(setting.env)


def _origin(setting, prefs):
    """Where the effective value comes from: 'prefs', 'env', or 'default'."""
    if setting.env in prefs and prefs[setting.env] is not None:
        return "prefs"
    if os.environ.get(setting.env) is not None:
        return "env"
    return "default"


def _cmd_list(_args):
    prefs = load_prefs()
    width = max(len(k) for k in SETTINGS)
    print(f"prefs file: {prefs_path()}")
    for key, setting in SETTINGS.items():
        value = _effective(setting)
        shown = value if value is not None else "(unset)"
        print(
            f"  {key.ljust(width)}  {shown:<10}  [{_origin(setting, prefs)}]"
            f"  {setting.env} = {setting.values}"
        )
    return 0


def _cmd_get(args):
    if len(args) != 1 or args[0] not in SETTINGS:
        return _usage_error("get <key>")
    setting = SETTINGS[args[0]]
    value = _effective(setting)
    print(value if value is not None else "(unset)")
    return 0


def _cmd_set(args):
    if len(args) != 2 or args[0] not in SETTINGS:
        return _usage_error("set <key> <value>")
    key, raw = args
    setting = SETTINGS[key]
    stored, err = setting.normalize(raw)
    if err is not None:
        print(f"error: {key}: {err}", file=sys.stderr)
        return 2
    prefs = load_prefs()
    prefs[setting.env] = stored
    _write_prefs(prefs)
    print(f"{key} = {stored}  (effective now; no restart needed)")
    return 0


def _cmd_reset(args):
    if len(args) != 1 or args[0] not in SETTINGS:
        return _usage_error("reset <key>")
    setting = SETTINGS[args[0]]
    prefs = load_prefs()
    if setting.env in prefs:
        del prefs[setting.env]
        _write_prefs(prefs)
    print(f"{args[0]} reset (now: {_effective(setting) or '(unset -> default)'})")
    return 0


def _cmd_path(_args):
    print(prefs_path())
    return 0


def _cmd_quota_reset(args):
    code, message = run_quota_reset(args)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def _usage_error(form):
    keys = ", ".join(SETTINGS)
    print(f"usage: statusline-ctl {form}\nkeys: {keys}", file=sys.stderr)
    return 2


def _server_usage_error():
    print("usage: statusline-ctl server <status|stop|restart>", file=sys.stderr)
    return 2


def _print_status_summary(port, summary):
    """The server's status reply as aligned `key  value` lines, plus the
    port (not part of the reply -- the caller already knew it from
    server.json in order to send the request)."""
    fields = dict(summary)
    fields.setdefault("port", port)
    width = max(len(key) for key in fields)
    for key in sorted(fields):
        print(f"  {key.ljust(width)}  {fields[key]}")


def _cmd_server_status():
    path = server_info_path()
    info = read_server_info(path)
    if info is None:
        print("no server running")
        return 0
    pid = info.get("pid")
    port = info.get("port")
    if port is None or pid_is_alive(pid) is False:
        print(f"stale server info (pid {pid}): {path}")
        return 0
    summary = request_status(port)
    if summary is None:
        print(f"stale server info (pid {pid} did not answer): {path}")
        return 0
    _print_status_summary(port, summary)
    return 0


def _stop_running_server():
    """Ask any running server to stop, and report whether the port is now
    free. True also when there was nothing to ask, since the caller's
    question is "is a server still holding this state directory", and False
    only when one was asked and was still there when the wait ran out."""
    path = server_info_path()
    info = read_server_info(path)
    if info is None:
        print("no server running")
        return True
    port = info.get("port")
    if port is None:
        print(f"stale server info (no port recorded): {path}")
        return True
    request_shutdown(port)
    if wait_until_gone(path):
        print("server stopped")
        return True
    print("shutdown requested; server did not stop within the wait")
    return False


def _cmd_server_stop():
    if not _stop_running_server():
        return 1
    return 0


def _cmd_server_restart():
    if not _stop_running_server():
        print(
            "error: not spawning a replacement while the old server is still up",
            file=sys.stderr,
        )
        return 1
    try:
        result = run_captured(
            [sys.executable, _CLIENT_SCRIPT, "--ensure-server"],
            timeout=_RESTART_TIMEOUT_SECONDS,
        )
    except ProcessTimeout as error:
        print(f"error: failed to start a replacement server: {error}", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print(
            f"error: failed to start a replacement server: {result.stderr.strip()}",
            file=sys.stderr,
        )
        return 1
    print("server restarted")
    return 0


_SERVER_SUBCOMMANDS = {
    "status": _cmd_server_status,
    "stop": _cmd_server_stop,
    "restart": _cmd_server_restart,
}


def _cmd_server(args):
    if len(args) != 1 or args[0] not in _SERVER_SUBCOMMANDS:
        return _server_usage_error()
    return _SERVER_SUBCOMMANDS[args[0]]()


_COMMANDS = {
    "list": _cmd_list,
    "get": _cmd_get,
    "set": _cmd_set,
    "reset": _cmd_reset,
    "path": _cmd_path,
    "server": _cmd_server,
    "quota-reset": _cmd_quota_reset,
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    command = _COMMANDS.get(argv[0])
    if command is None:
        print(f"error: unknown command {argv[0]!r}", file=sys.stderr)
        return _usage_error("<list|get|set|reset|path|server|quota-reset> ...")
    return command(argv[1:])


if __name__ == "__main__":
    sys.exit(main())

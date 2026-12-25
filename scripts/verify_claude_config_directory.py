"""Verify that CLAUDE_CONFIG_DIR moves the Claude app directory for every
reader and writer: the package, the client's own resolution, the control
script and the beacon's transcript lookup. Every check runs against a
temporary home and a temporary config directory.

Run from anywhere; imports / resolves from agent-statusline by path.
"""

import contextlib
import io
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import statusline_client as client
import statusline_client_support as support
import statusline_ctl
from scripts._install_stubs import fake_home
from statusline_lib import base, beacon, beacon_cache
from statusline_lib.claude_mod_install import claude_config_directory

_VARIABLE = "CLAUDE_CONFIG_DIR"
_CLEARED = (
    _VARIABLE,
    "CLAUDE_STATE_DIR",
    "ANTIGRAVITY_STATE_DIR",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "STATUSLINE_PLATFORM",
    "STATUSLINE_PREFS_PATH",
)


def _expect(failures, label, actual, expected):
    if actual != expected:
        failures.append(f"{label}: expected {expected!r}, got {actual!r}")


@contextlib.contextmanager
def _environment(**values):
    """The process environment with every variable that steers directory
    resolution cleared, then `values` applied."""
    saved = dict(os.environ)
    for name in _CLEARED:
        os.environ.pop(name, None)
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _both_app_directories():
    return (base.app_dir(), client.application_directory())


def check_unset_and_empty_keep_the_home_directory(failures, home):
    default = os.path.join(home, ".claude")
    for label, values in (("unset", {}), ("empty", {_VARIABLE: ""})):
        with _environment(**values):
            _expect(failures, label, _both_app_directories(), (default, default))


def check_a_set_value_moves_state_and_preferences(failures, home, config):
    missing = os.path.join(config, "not-created-yet")
    with _environment(**{_VARIABLE: missing}):
        _expect(failures, "set", _both_app_directories(), (missing, missing))
        state = os.path.join(missing, "state")
        _expect(failures, "package state", base.state_dir(), state)
        _expect(failures, "client state", client.state_directory(), state)
        with contextlib.redirect_stdout(io.StringIO()):
            status = statusline_ctl.main(["set", "compact", "always"])
        _expect(failures, "ctl exit status", status, 0)
        preferences = os.path.join(missing, ".statusline-prefs.json")
        _expect(failures, "ctl wrote there", os.path.isfile(preferences), True)
        _expect(
            failures,
            "client reads there",
            client._preference("STATUSLINE_COMPACT"),
            "always",
        )
    _expect(
        failures,
        "home left alone",
        os.path.exists(os.path.join(home, ".claude")),
        False,
    )


def check_tilde_and_relative_values(failures):
    """The installer's rule: a tilde is literal, a relative value resolves
    against the working directory."""
    for value in ("~/alternate", os.path.join("relative", "..", "alternate")):
        expected = os.path.normpath(os.path.abspath(value))
        with _environment(**{_VARIABLE: value}):
            _expect(failures, value, _both_app_directories(), (expected, expected))
            _expect(
                failures,
                f"installer {value}",
                claude_config_directory(os.environ),
                expected,
            )


def check_other_platforms_keep_their_directories(failures, home, config):
    for platform, parts in (
        ("qwen", (".qwen",)),
        ("kimi", (".kimi-code",)),
        ("antigravity", (".gemini", "antigravity-cli")),
    ):
        expected = os.path.join(home, *parts)
        with _environment(**{_VARIABLE: config, "STATUSLINE_PLATFORM": platform}):
            _expect(failures, platform, _both_app_directories(), (expected, expected))


def _write_transcript(root, session_id):
    project = os.path.join(root, "projects", "fixture-project")
    os.makedirs(project, exist_ok=True)
    path = os.path.join(project, f"{session_id}.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{}\n")
    return path


def check_the_beacon_finds_the_transcript(failures, home, config):
    # Brackets are glob syntax, and a directory name may carry them.
    directory = os.path.join(config, "profile[1]")
    _write_transcript(os.path.join(home, ".claude"), "only-in-home")
    expected = _write_transcript(directory, "in-config")
    with _environment(**{_VARIABLE: directory}):
        _expect(
            failures,
            "transcript in config directory",
            beacon._find_session_jsonl("in-config"),
            expected,
        )
        _expect(
            failures,
            "home transcript ignored",
            beacon._find_session_jsonl("only-in-home"),
            None,
        )


def _walker_arguments(state):
    calls = []
    original = beacon_cache._walker_subcommand

    def record(*arguments, **_options):
        calls.append(list(arguments))
        return {}

    beacon_cache._walker_subcommand = record
    try:
        os.environ["CLAUDE_STATE_DIR"] = state
        beacon_cache.refresh_beacon_latest_cache("walker-session")
    finally:
        beacon_cache._walker_subcommand = original
    return calls[0]


def check_the_walker_is_pointed_at_the_config_directory(failures, config):
    """agent-walker reads ~/.claude/projects unless it is told otherwise."""
    state = os.path.join(config, "walker-state")
    plain = ["beacons-latest", "--session-id", "walker-session", "--no-config"]
    with _environment():
        _expect(failures, "walker unset", _walker_arguments(state), plain)
    with _environment(**{_VARIABLE: config}):
        _expect(
            failures,
            "walker set",
            _walker_arguments(state),
            [*plain, "--projects-root", os.path.join(config, "projects")],
        )
    with _environment(**{_VARIABLE: config, "STATUSLINE_PLATFORM": "qwen"}):
        _expect(failures, "walker qwen", _walker_arguments(state), plain)


def check_the_bias_walk_is_pointed_at_the_config_directory(failures, config):
    calls = []
    original = beacon._walker_subcommand

    def record(*arguments, **_options):
        calls.append(list(arguments))
        return {}

    beacon._walker_subcommand = record
    try:
        with _environment(**{_VARIABLE: config}):
            beacon.refresh_bias_factor_cache(18000)
    finally:
        beacon._walker_subcommand = original
    _expect(
        failures,
        "bias walk root",
        calls[0][-2:],
        ["--projects-root", os.path.join(config, "projects")],
    )


def check_the_server_of_another_directory_is_not_found(failures, home, config):
    """A server started without the variable publishes under ~/.claude, which
    a client with the variable never reads, and the server this client starts
    inherits the variable."""
    with _environment():
        default_info = client.server_info_path()
    spawned = []
    original = support._spawner
    support._spawner = lambda command, env: spawned.append(env)
    try:
        with _environment(**{_VARIABLE: config}):
            info = client.server_info_path()
            client.ensure_server(None, "missing")
    finally:
        support._spawner = original
    _expect(
        failures,
        "default server.json",
        default_info,
        os.path.join(home, ".claude", "state", "server.json"),
    )
    _expect(
        failures,
        "alternate server.json",
        info,
        os.path.join(config, "state", "server.json"),
    )
    _expect(
        failures,
        "spawned server environment",
        [environment.get(_VARIABLE) for environment in spawned],
        [config],
    )


def check(failures):
    with fake_home() as home, tempfile.TemporaryDirectory() as config:
        config = os.path.normpath(os.path.abspath(config))
        check_unset_and_empty_keep_the_home_directory(failures, home)
        check_a_set_value_moves_state_and_preferences(failures, home, config)
        check_tilde_and_relative_values(failures)
        check_other_platforms_keep_their_directories(failures, home, config)
        check_the_server_of_another_directory_is_not_found(failures, home, config)
        check_the_walker_is_pointed_at_the_config_directory(failures, config)
        check_the_bias_walk_is_pointed_at_the_config_directory(failures, config)
        check_the_beacon_finds_the_transcript(failures, home, config)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: CLAUDE_CONFIG_DIR moves every Claude directory reader and writer")


if __name__ == "__main__":
    main()

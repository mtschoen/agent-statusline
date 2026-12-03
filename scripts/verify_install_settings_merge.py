"""Verify statusline_lib.settings_io (generic JSON load/atomic-write) and
statusline_lib.claude_family_install (the pure merge helpers extracted from
install.py's near-identical _install_claude / _install_antigravity, wave-2
install-side dedup): missing-script detection, the desired-entries shape,
the already-current check, and the in-place settings merge -- same
dict-in/dict-out shape as nudge_install.py and codex_install.py, so
install.py stays the only place that does I/O and prints progress (aislop's
python-print-debug rule only exempts recognized CLI entry points, and
statusline_lib modules aren't one).

Also smoke-tests install.py itself end to end for the claude and
antigravity platforms against an isolated fake HOME, and (when bash is on
PATH) executes the installed shell wrapper to prove it resolves the shared
interpreter-probe shim and renders.

Exercises real temp-file I/O for settings_io (there is no in-memory
substitute for atomic replace) following scripts/verify_prefs.py's tempfile
pattern. Run from anywhere.
"""
# Over the ~500-line soft guideline on purpose: it keeps the related
# filesystem and installer contracts together in one runnable check.

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import installer as install
from scripts._client_environment import isolated_client_environment
from scripts._install_stubs import fake_home as _fake_home
from scripts._server_wait_helpers import server_json_appeared
from statusline_lib.claude_family_install import (
    describe_statusline_family,
    desired_statusline_entries,
    merge_statusline_family_settings,
    missing_required_scripts,
    statusline_family_already_current,
)
from statusline_lib.server_socket import SPAWN_LOCK_FILENAME
from statusline_lib.settings_io import atomic_write_settings, load_settings

_TEXT_ENCODING = "utf-8"
_SUBPROCESS_TIMEOUT_SECONDS = int(
    os.environ.get("STATUSLINE_TEST_SUBPROCESS_TIMEOUT_SECONDS", "60")
)


@contextlib.contextmanager
def _tmp_dir():
    with tempfile.TemporaryDirectory(prefix="statusline-install-") as d:
        yield d


# ---- statusline_lib.settings_io -------------------------------------------


def _check_load_missing_returns_empty(failures):
    with _tmp_dir() as d:
        got = load_settings(os.path.join(d, "does-not-exist.json"))
        if got != {}:
            failures.append(f"missing settings file should load as {{}}, got {got!r}")


def _check_load_empty_file_returns_empty(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "settings.json")
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            f.write("   \n")
        got = load_settings(path)
        if got != {}:
            failures.append(f"blank settings file should load as {{}}, got {got!r}")


def _check_load_valid_object(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "settings.json")
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump({"foo": "bar"}, f)
        got = load_settings(path)
        if got != {"foo": "bar"}:
            failures.append(f"valid settings object should round-trip, got {got!r}")


def _check_load_non_object_raises_value_error(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "settings.json")
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump([1, 2, 3], f)
        try:
            load_settings(path)
            failures.append("a top-level JSON array should raise ValueError")
        except ValueError as e:
            if "not a JSON object" not in str(e):
                failures.append(f"unexpected ValueError message: {e}")


def _check_load_malformed_json_raises_decode_error(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "settings.json")
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            f.write("{not valid json")
        try:
            load_settings(path)
            failures.append("malformed JSON should raise JSONDecodeError")
        except json.JSONDecodeError:
            pass


def _check_atomic_write_creates_parent_and_round_trips(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "nested", "settings.json")
        atomic_write_settings(path, {"a": 1})
        if not os.path.exists(path):
            failures.append("atomic_write_settings should create missing parent dirs")
        if os.path.exists(path + ".tmp"):
            failures.append("atomic_write_settings should not leave a .tmp file behind")
        with open(path, encoding=_TEXT_ENCODING) as f:
            if json.load(f) != {"a": 1}:
                failures.append("written settings did not round-trip")


def _check_atomic_write_preserves_sibling_and_cleans_up(failures):
    with _tmp_dir() as d:
        path = os.path.join(d, "settings.json")
        sibling = path + ".tmp"
        with open(sibling, "wb") as f:
            f.write(_SIBLING_DRAFT)
        with patch("os.replace", side_effect=OSError("boom")):
            try:
                atomic_write_settings(path, {"a": 1})
                failures.append("a failed replace should propagate")
            except OSError as error:
                if "boom" not in str(error):
                    failures.append(f"unexpected error: {error}")
        with open(sibling, "rb") as f:
            if f.read() != _SIBLING_DRAFT:
                failures.append("failed write altered the sibling file")
        if sorted(os.listdir(d)) != ["settings.json.tmp"]:
            failures.append(f"failed write left stray files: {os.listdir(d)}")
        atomic_write_settings(path, {"a": 1})
        with open(sibling, "rb") as f:
            if f.read() != _SIBLING_DRAFT:
                failures.append("successful write altered the sibling file")


def _check_atomic_write_bare_filename(failures):
    previous = os.getcwd()
    try:
        with _tmp_dir() as d:
            os.chdir(d)
            with open("bare.json.tmp", "wb") as f:
                f.write(_SIBLING_DRAFT)
            real_replace = os.replace
            staged = []

            def recording_replace(source, destination):
                staged.append((source, destination))
                return real_replace(source, destination)

            with patch("os.replace", recording_replace):
                atomic_write_settings("bare.json", {"a": 1})
            if len(staged) != 1 or not os.path.samefile(
                os.path.dirname(os.path.abspath(staged[0][0])), d
            ):
                failures.append(f"bare write staged outside its directory: {staged}")
            with open("bare.json", encoding=_TEXT_ENCODING) as f:
                if json.load(f) != {"a": 1}:
                    failures.append("bare filename write did not round-trip")
            with open("bare.json.tmp", "rb") as f:
                if f.read() != _SIBLING_DRAFT:
                    failures.append("bare filename write altered the sibling")
            if sorted(os.listdir(".")) != ["bare.json", "bare.json.tmp"]:
                failures.append(f"stray files after bare write: {os.listdir('.')}")
            os.chdir(previous)
    finally:
        os.chdir(previous)


def _check_atomic_write_file_mode_matches_plain_replace(failures):
    """The writer adds no permission handling: a replaced or created file gets
    what a plain open-and-replace gives it, 0o666 under the process umask."""
    if os.name == "nt":
        return
    previous_umask = os.umask(0o027)
    try:
        with _tmp_dir() as d:
            for name, existing_mode in (
                ("created.json", None),
                ("existing.json", 0o600),
            ):
                path = os.path.join(d, name)
                reference = os.path.join(d, f"reference-{name}")
                if existing_mode is not None:
                    for target in (path, reference):
                        with open(target, "w", encoding=_TEXT_ENCODING) as handle:
                            handle.write("{}")
                        os.chmod(target, existing_mode)
                atomic_write_settings(path, {"a": 1})
                with open(f"{reference}.stage", "w", encoding=_TEXT_ENCODING) as handle:
                    handle.write("{}")
                os.replace(f"{reference}.stage", reference)
                mode = os.stat(path).st_mode & 0o7777
                expected = os.stat(reference).st_mode & 0o7777
                if mode != expected or mode != 0o640:
                    failures.append(
                        f"{name} got mode {mode:o}, plain replace gives {expected:o}"
                    )
    finally:
        os.umask(previous_umask)


# ---- statusline_lib.claude_family_install ----------------------------------

_NUDGE_SENTINEL = "#managed-by:test"
_MAIN_COMMAND = 'py -3 "/repo/statusline.py"'
_SUBAGENT_COMMAND = 'py -3 "/repo/subagent_statusline.py"'
_NUDGE_COMMAND = f'py -3 "/repo/wrap_nudge.py" {_NUDGE_SENTINEL}'
_NUDGE_MARKERS = (_NUDGE_SENTINEL,)
_NUDGE_SENTINEL_VALUE = "agent-statusline/wrap-nudge"
_OLD_NUDGE = f'python3 "/old/wrap_nudge.py" || true #managed-by:{_NUDGE_SENTINEL_VALUE}'


def _check_missing_required_scripts(failures):
    with _tmp_dir() as d:
        present = os.path.join(d, "present.py")
        with open(present, "w", encoding=_TEXT_ENCODING) as f:
            f.write("# stub\n")
        missing_one = os.path.join(d, "missing.py")

        got = missing_required_scripts(present, missing_one)
        if got != (missing_one,):
            failures.append(f"expected only the missing path back, got {got!r}")

        got = missing_required_scripts(present)
        if got != ():
            failures.append(
                f"all-present should report no missing scripts, got {got!r}"
            )

        got = missing_required_scripts(missing_one, present)
        if got != (missing_one,):
            failures.append(
                f"missing script should be reported regardless of position, got {got!r}"
            )


def _check_desired_statusline_entries_shape(failures):
    desired_statusline, desired_subagent = desired_statusline_entries(
        _MAIN_COMMAND, _SUBAGENT_COMMAND, 3
    )
    if desired_statusline != {
        "type": "command",
        "command": _MAIN_COMMAND,
        "refreshInterval": 3,
    }:
        failures.append(f"unexpected desired_statusline shape: {desired_statusline!r}")
    if desired_subagent != {"type": "command", "command": _SUBAGENT_COMMAND}:
        failures.append(f"unexpected desired_subagent shape: {desired_subagent!r}")


def _check_already_current_and_merge_round_trip(failures):
    desired_statusline, desired_subagent = desired_statusline_entries(
        _MAIN_COMMAND, _SUBAGENT_COMMAND, 3
    )
    settings = {}

    if statusline_family_already_current(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, _NUDGE_COMMAND
    ):
        failures.append("empty settings should not already be current")

    merge_statusline_family_settings(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, _NUDGE_COMMAND
    )

    if settings.get("statusLine") != desired_statusline:
        failures.append(f"merge should install statusLine, got {settings!r}")
    if settings.get("subagentStatusLine") != desired_subagent:
        failures.append(f"merge should install subagentStatusLine, got {settings!r}")
    hooks = settings.get("hooks") or {}
    if not hooks.get("UserPromptSubmit"):
        failures.append(f"merge should also install the nudge hook, got {settings!r}")

    if not statusline_family_already_current(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, _NUDGE_COMMAND
    ):
        failures.append("settings should be current immediately after merge")


def _check_already_current_requires_every_piece(failures):
    # Each of the three pieces (statusLine, subagentStatusLine, nudge hook)
    # must independently gate already-current -- a partial match (e.g. an
    # older install that predates the nudge hook) is not current.
    desired_statusline, desired_subagent = desired_statusline_entries(
        _MAIN_COMMAND, _SUBAGENT_COMMAND, 3
    )
    settings = {
        "statusLine": desired_statusline,
        "subagentStatusLine": desired_subagent,
    }
    if statusline_family_already_current(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, _NUDGE_COMMAND
    ):
        failures.append(
            "settings missing the nudge hook should not be reported already-current"
        )


def _check_no_nudge_family_helpers(failures):
    # A nudge_command of None means "Claude Code does not register the nudge":
    # the sentinel entry is absent for already-current, removed by the merge
    # (every other UserPromptSubmit entry kept), and not described.
    desired_statusline, desired_subagent = desired_statusline_entries(
        _MAIN_COMMAND, _SUBAGENT_COMMAND, 3
    )
    unrelated = {"hooks": [{"type": "command", "command": "echo unrelated"}]}
    settings = {
        "statusLine": desired_statusline,
        "subagentStatusLine": desired_subagent,
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": _NUDGE_COMMAND}]},
                unrelated,
            ]
        },
    }
    if statusline_family_already_current(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, None
    ):
        failures.append("a leftover nudge entry should not be reported current")
    merge_statusline_family_settings(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, None
    )
    if settings["hooks"]["UserPromptSubmit"] != [unrelated]:
        failures.append(f"merge should drop only the nudge, got {settings!r}")
    if not statusline_family_already_current(
        settings, desired_statusline, desired_subagent, _NUDGE_MARKERS, None
    ):
        failures.append("settings without the nudge should be current")
    lines = describe_statusline_family(_MAIN_COMMAND, None, None, "server cmd")
    if any("UserPromptSubmit" in line for line in lines) or len(lines) != 3:
        failures.append(f"description should omit the nudge line, got {lines!r}")


def _run_install_claude(dry_run):
    registrar = Mock(return_value=(False, "registration skipped"))
    output = io.StringIO()
    with (
        patch.object(install, "register_agent_row_mod", registrar),
        contextlib.redirect_stdout(output),
    ):
        code = install._install_claude(REPO, dry_run=dry_run)
    return code, output.getvalue()


def _check_install_claude_removes_existing_nudge(failures):
    # Settings written by an older install carry the sentinel entry. A Claude
    # install removes it, keeps every other UserPromptSubmit entry, and a
    # second run reports already current.
    with _fake_home() as home:
        path = Path(home, ".claude", "settings.json")
        path.parent.mkdir(parents=True)
        unrelated = {"hooks": [{"type": "command", "command": "echo unrelated"}]}
        old = {
            "hooks": {
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": _OLD_NUDGE}]},
                    unrelated,
                ]
            }
        }
        path.write_text(json.dumps(old), encoding=_TEXT_ENCODING)
        code, output = _run_install_claude(dry_run=True)
        if code != 0 or _NUDGE_SENTINEL_VALUE in output:
            failures.append(f"claude dry run should print no nudge, got {output!r}")
        code, output = _run_install_claude(dry_run=False)
        settings = load_settings(path)
        if code != 0 or settings["hooks"]["UserPromptSubmit"] != [unrelated]:
            failures.append(f"claude install should drop only the nudge: {settings!r}")
        if "UserPromptSubmit" in output:
            failures.append(f"claude report should omit the nudge line: {output!r}")
        code, output = _run_install_claude(dry_run=False)
        if code != 0 or "already current" not in output:
            failures.append(f"second claude run should be current, got {output!r}")


def _check_agy_commands_cross_platform(failures):
    from statusline_lib.agy_install import agy_install_commands, plan_agy_install

    for simulated_os, expected_launcher in (("nt", "py -3"), ("posix", "python3")):
        with patch("statusline_lib.agy_install.os.name", simulated_os):
            _, _, _, srv_cmd, ndg_cmd = agy_install_commands(REPO)
            if not srv_cmd.startswith(expected_launcher) or not ndg_cmd.startswith(
                expected_launcher
            ):
                failures.append(f"unexpected launcher for {simulated_os}: {srv_cmd!r}")
    # Error branches in plan_agy_install: missing script, bad settings, bad hooks.
    code_miss, errs_miss, _, _ = plan_agy_install(
        "/definitely/missing/repo", lambda _p: ({}, None), False
    )
    if code_miss != 1 or not errs_miss:
        failures.append("plan_agy_install should fail on missing repo scripts")
    code_set, errs_set, _, _ = plan_agy_install(
        REPO, lambda _p: (None, "bad settings"), False
    )
    if code_set != 1 or errs_set != ("bad settings",):
        failures.append("plan_agy_install should propagate settings load error")
    calls = []
    code_hk, errs_hk, _, _ = plan_agy_install(
        REPO,
        lambda _p: (
            calls.append(1) or (({}, None) if len(calls) == 1 else (None, "bad hooks"))
        ),
        False,
    )
    if code_hk != 1 or errs_hk != ("bad hooks",):
        failures.append("plan_agy_install should propagate hooks load error")


def _seed_legacy_antigravity_home(home):
    settings_path = Path(home, ".gemini", "antigravity-cli", "settings.json")
    hooks_path = Path(home, ".gemini", "config", "hooks.json")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_server = "py -3 statusline_client.py --ensure-server"
    settings_path.write_text(
        json.dumps(
            {
                "model": "Gemini 4 Carbon (High)",
                "subagentStatusLine": {"type": "command", "command": "legacy"},
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": _OLD_NUDGE}]}
                    ],
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": legacy_server}]}
                    ],
                },
            }
        ),
        encoding=_TEXT_ENCODING,
    )
    hooks_path.write_text(
        json.dumps(
            {
                "aislop": {
                    "PreInvocation": [
                        {"type": "command", "command": "python3 aislop.py"}
                    ]
                }
            }
        ),
        encoding=_TEXT_ENCODING,
    )
    return settings_path, hooks_path


def _check_install_antigravity_keeps_nudge(failures):
    _check_agy_commands_cross_platform(failures)
    with _fake_home() as home:
        settings_path, hooks_path = _seed_legacy_antigravity_home(home)
        dry_out = io.StringIO()
        with contextlib.redirect_stdout(dry_out):
            dry_code = install._install_antigravity(REPO, dry_run=True)
        if dry_code != 0 or "agent-statusline" not in dry_out.getvalue():
            failures.append(f"antigravity dry-run failed: {dry_out.getvalue()!r}")
        with contextlib.redirect_stdout(io.StringIO()):
            code = install._install_antigravity(REPO, dry_run=False)
        settings = load_settings(settings_path)
        hooks_cfg = load_settings(hooks_path)
        if code != 0 or "hooks" in settings or "subagentStatusLine" in settings:
            failures.append(f"antigravity install left legacy keys: {settings!r}")
        if "aislop" not in hooks_cfg:
            failures.append(f"antigravity install dropped aislop group: {hooks_cfg!r}")
        group = hooks_cfg.get("agent-statusline") or {}
        pre_cmds = [h.get("command", "") for h in group.get("PreInvocation", [])]
        ses_cmds = [h.get("command", "") for h in group.get("SessionStart", [])]
        if len(pre_cmds) != 1 or "wrap_nudge.py" not in pre_cmds[0]:
            failures.append(f"missing wrap_nudge.py in hooks.json: {pre_cmds!r}")
        if len(ses_cmds) != 1 or "--ensure-server" not in ses_cmds[0]:
            failures.append(f"missing ensure-server in hooks.json: {ses_cmds!r}")
        for flag in (False, True):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = install._install_antigravity(REPO, dry_run=flag)
            if rc != 0 or "already current" not in buf.getvalue():
                failures.append(
                    f"repeat run (dry_run={flag}) not current: {buf.getvalue()!r}"
                )
        hooks_cfg["agent-statusline"]["enabled"] = False
        atomic_write_settings(hooks_path, hooks_cfg)
        opt_out_buf = io.StringIO()
        with contextlib.redirect_stdout(opt_out_buf):
            opt_out_rc = install._install_antigravity(REPO, dry_run=False)
        if opt_out_rc != 0 or "already current" not in opt_out_buf.getvalue():
            failures.append(
                f"enabled:false opt-out should stay already current: {opt_out_buf.getvalue()!r}"
            )
        settings["statusLine"] = {"type": "command", "command": "stale"}
        atomic_write_settings(settings_path, settings)
        with contextlib.redirect_stdout(io.StringIO()):
            refresh_rc = install._install_antigravity(REPO, dry_run=False)
        refreshed_hooks = load_settings(hooks_path)
        if (
            refresh_rc != 0
            or refreshed_hooks["agent-statusline"].get("enabled") is not False
        ):
            failures.append(
                f"reinstall must preserve enabled:false opt-out: {refreshed_hooks!r}"
            )


# ---- install.py end-to-end smoke -------------------------------------------


_SIBLING_DRAFT = b"unrelated draft owned by someone else\n"


def _check_claude_settings_destination(variable, active, inactive, failures):
    sentinel = b'{"profile": "inactive"}\n'
    inactive.parent.mkdir(parents=True, exist_ok=True)
    inactive.write_bytes(sentinel)
    draft = active.parent / "settings.json.tmp"
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_bytes(_SIBLING_DRAFT)
    override = {} if variable is None else {"CLAUDE_CONFIG_DIR": variable}
    run = Mock(side_effect=AssertionError("unexpected Claude invocation"))
    which = Mock(return_value=None if variable is None else "claude")
    registrar = partial(install.register_agent_row_mod, which=which, run=run)
    output = io.StringIO()
    with (
        patch.dict(os.environ, override),
        patch.object(install, "register_agent_row_mod", registrar),
        contextlib.redirect_stdout(output),
    ):
        code = install._install_claude(REPO, dry_run=False)
    if variable is not None:
        which.assert_not_called()
        expected = (
            "agent rows: mod registration skipped for CLAUDE_CONFIG_DIR; "
            "using subagentStatusLine"
        )
        if expected not in output.getvalue().splitlines():
            failures.append(f"missing alternate config message for {variable!r}")
    if not draft.is_file() or draft.read_bytes() != _SIBLING_DRAFT:
        failures.append(f"CLAUDE_CONFIG_DIR {variable!r} lost sibling {draft}")
    if inactive.read_bytes() != sentinel:
        failures.append(f"CLAUDE_CONFIG_DIR {variable!r} changed {inactive}")
    settings = load_settings(active)
    if code or not (settings.get("statusLine") and settings.get("subagentStatusLine")):
        failures.append(f"missing status lines at {active} (exit {code})")
    hooks = settings.get("hooks", {})
    if not hooks.get("SessionStart"):
        failures.append(f"missing installer hooks at {active}")
    if _NUDGE_SENTINEL_VALUE in json.dumps(settings):
        failures.append(f"Claude Code must not register the nudge at {active}")


def _check_install_claude_follows_config_dir_variable(failures):
    for value in (None, "", "~/.claude/", "absolute"):
        with _fake_home() as home, _tmp_dir() as scratch:
            default = Path(home, ".claude", "settings.json")
            override = str(Path(scratch, "custom")) if value == "absolute" else value
            active = (
                default
                if override is None
                else Path(scratch, override, "settings.json")
            )
            inactive = Path(scratch, "settings.json") if override is None else default
            previous = os.getcwd()
            try:
                os.chdir(scratch)
                _check_claude_settings_destination(override, active, inactive, failures)
            finally:
                os.chdir(previous)


_PROFILE_SENTINELS = {
    "enabledPlugins": {"sentinel@market": True},
    "extraKnownMarketplaces": {"market": {"source": "sentinel"}},
}


def _check_dot_dot_override_hits_active_file(prefix, failures, make_prefix=None):
    """`<prefix>/../custom` must merge into cwd/custom, not an empty file."""
    with _fake_home(), _tmp_dir() as scratch:
        active = Path(scratch, "custom", "settings.json")
        active.parent.mkdir()
        active.write_text(json.dumps(_PROFILE_SENTINELS), encoding="utf-8")
        if make_prefix is not None:
            make_prefix(Path(scratch, prefix), Path(scratch, "deep", "elsewhere"))
        previous = os.getcwd()
        try:
            os.chdir(scratch)
            with (
                patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": f"{prefix}/../custom"}),
                patch.object(install, "register_agent_row_mod") as registrar,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                registrar.return_value = (False, "skipped")
                code = install._install_claude(REPO, dry_run=False)
        finally:
            os.chdir(previous)
        settings = load_settings(active)
        for key, value in _PROFILE_SENTINELS.items():
            if settings.get(key) != value:
                failures.append(f"{prefix}/../custom dropped {key}")
        if code or not settings.get("statusLine"):
            failures.append(f"{prefix}/../custom did not install (exit {code})")
        if make_prefix is None and Path(scratch, prefix).exists():
            failures.append(f"{prefix}/../custom created {prefix}")


def _check_install_claude_normalizes_dot_dot_override(failures):
    _check_dot_dot_override_hits_active_file("missing", failures)
    if os.name == "posix":
        _check_dot_dot_override_hits_active_file(
            "link",
            failures,
            make_prefix=lambda link, target: (
                target.mkdir(parents=True),
                link.symlink_to(target),
            ),
        )


def _copy_checkout_with_spaces(scratch):
    """Copy the checkout's runnable scripts and statusline_lib into a scratch
    directory named 'checkout with spaces'."""
    spaced_repository = os.path.join(scratch, "checkout with spaces")
    os.makedirs(spaced_repository, exist_ok=True)
    for entry in os.scandir(REPO):
        if entry.is_file() and entry.name.endswith((".py", ".sh")):
            shutil.copy2(entry.path, os.path.join(spaced_repository, entry.name))
    shutil.copytree(
        os.path.join(REPO, "statusline_lib"),
        os.path.join(spaced_repository, "statusline_lib"),
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    return spaced_repository


def _clean_windows_shell_environment(home, scratch, state_directory):
    """Build (command_processor, environment) for an isolated Windows shell
    check with scratch profile, config, temp, and state directories and a
    minimal system-only PATH."""
    system_root = (
        os.environ.get("SYSTEMROOT")
        or os.environ.get("WINDIR")
        or os.path.join(
            os.path.splitdrive(sys.executable)[0] or "C:", os.sep, "Windows"
        )
    )
    command_processor = os.environ.get("COMSPEC") or os.path.join(
        system_root, "System32", "cmd.exe"
    )
    path_entries = []
    # cmd searches its working directory first. Supply the launcher's -3
    # contract there so the quoting check uses the interpreter running this
    # suite, independent of the service account's registered Store Pythons.
    Path(scratch, "py.cmd").write_text(
        '@if not "%1"=="-3" exit /b 2\n@"%TEST_PYTHON%" %2 %3 %4 %5 %6 %7 %8 %9\n',
        encoding="ascii",
    )
    for candidate in (
        os.path.dirname(command_processor),
        os.path.join(system_root, "System32"),
        system_root,
    ):
        if candidate and candidate not in path_entries:
            path_entries.append(candidate)
    appdata_directory = os.path.join(scratch, "appdata")
    local_appdata_directory = os.path.join(scratch, "localappdata")
    config_directory = os.path.join(scratch, "config")
    temp_directory = os.path.join(scratch, "temp")
    for directory in (
        appdata_directory,
        local_appdata_directory,
        config_directory,
        temp_directory,
    ):
        os.makedirs(directory, exist_ok=True)
    environment = isolated_client_environment(
        home,
        state_directory=state_directory,
        encoding=_TEXT_ENCODING,
        APPDATA=appdata_directory,
        LOCALAPPDATA=local_appdata_directory,
        XDG_CONFIG_HOME=config_directory,
        TEMP=temp_directory,
        TMP=temp_directory,
        TMPDIR=temp_directory,
        TEST_PYTHON=sys.executable,
        ANTIGRAVITY_STATE_DIR=state_directory,
        STATUSLINE_SPAWN_LOCK_STALE_SECONDS="3600",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.path.join(config_directory, "gitconfig"),
        COMSPEC=command_processor,
        ComSpec=None,
        PATH=os.path.pathsep.join(path_entries),
        Path=None,
    )
    return command_processor, environment


def _check_install_antigravity_smoke(failures):
    with _fake_home() as home, _tmp_dir() as scratch:
        spaced_repository = _copy_checkout_with_spaces(scratch)
        with (
            patch.object(
                sys,
                "argv",
                [
                    "install.py",
                    "--repo",
                    spaced_repository,
                    "--platform",
                    "antigravity",
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = install.main()
        if code != 0:
            failures.append(
                f"install.py antigravity smoke should return 0, got {code!r}"
            )
        settings_path = os.path.join(
            home, ".gemini", "antigravity-cli", "settings.json"
        )
        if not os.path.exists(settings_path):
            failures.append(
                "install.py antigravity smoke should write "
                "~/.gemini/antigravity-cli/settings.json"
            )
            return
        with open(settings_path, encoding=_TEXT_ENCODING) as f:
            settings = json.load(f)
        status_line = settings.get("statusLine") or {}
        command = status_line.get("command", "")
        if "--statusline-platform antigravity" not in command:
            failures.append(
                f"antigravity command should carry the routing flag, got {command!r}"
            )
        if os.name != "nt":
            return
        with _isolated_state_spawn_lock_held() as (_inherited, state_directory):
            command_processor, environment = _clean_windows_shell_environment(
                home, scratch, state_directory
            )
            result = subprocess.run(
                f'"{command_processor}" /d /s /c {command}',
                executable=command_processor,
                input="{}",
                capture_output=True,
                text=True,
                encoding=_TEXT_ENCODING,
                errors="replace",
                cwd=scratch,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
                env=environment,
                check=False,
            )
            server_info_path = os.path.join(state_directory, "server.json")
            if server_json_appeared(server_info_path):
                failures.append(
                    "antigravity statusLine command should not have spawned a "
                    f"real server (spawn lock held): {server_info_path} appeared"
                )
        if result.returncode != 0:
            failures.append(
                "antigravity statusLine command failed across cmd.exe with a "
                f"spaced checkout (exit {result.returncode}): "
                f"command={command!r} stderr={result.stderr!r}"
            )
        if not result.stdout.strip():
            failures.append(
                "antigravity statusLine command should write a non-empty "
                f"status line, got stdout={result.stdout!r}"
            )


@contextlib.contextmanager
def _isolated_state_spawn_lock_held():
    """Hold a fresh spawn lock in an isolated temp state directory, routed
    there via CLAUDE_STATE_DIR -- the env var base.state_dir() and
    statusline_client.py's state_directory() both check first, ahead of any
    ~/.claude resolution, so the real ~/.claude/state is never touched.
    Yields (environment, state_directory) for the caller's subprocess."""
    with tempfile.TemporaryDirectory(prefix="statusline-real-home-state-") as state_dir:
        lock_path = os.path.join(state_dir, SPAWN_LOCK_FILENAME)
        with open(lock_path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump({"pid": os.getpid(), "at": time.time()}, f)
        environment = dict(os.environ)
        environment["CLAUDE_STATE_DIR"] = state_dir
        yield environment, state_dir


def _check_installed_wrapper_resolves_shim(failures):
    # Executes the real statusline-command.sh (not a copy) from its repo
    # location -- proves the sourced interpreter-probe.sh shim actually
    # resolves relative to the sourcing script and the wrapper still renders.
    bash = shutil.which("bash")
    if bash is None:
        print("SKIP: bash not on PATH -- cannot exercise the shell wrapper here")
        return
    with _isolated_state_spawn_lock_held() as (environment, state_directory):
        result = subprocess.run(
            [bash, os.path.join(REPO, "statusline-command.sh")],
            input="{}",
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
            check=False,
        )
        server_info_path = os.path.join(state_directory, "server.json")
        if server_json_appeared(server_info_path):
            failures.append(
                f"statusline-command.sh should not have spawned a real server "
                f"(the spawn lock should have blocked it): {server_info_path} appeared"
            )
    if result.returncode != 0:
        failures.append(
            f"statusline-command.sh should exit 0 via the sourced shim, "
            f"got {result.returncode}: stderr={result.stderr!r}"
        )
    if not result.stdout.strip():
        failures.append("statusline-command.sh should render non-empty output")


def _check_interpreter_probe_broken_py_fallback(failures):
    from scripts.verify_interpreter_probe import _check_broken_py_fallback

    bash = shutil.which("bash")
    if bash is not None:
        _check_broken_py_fallback(
            failures, bash, os.path.join(REPO, "interpreter-probe.sh")
        )


def _check_interpreter_probe_cache_used_on_second_call(failures):
    from scripts.verify_interpreter_probe import _check_cache_hit_skips_execution

    bash = shutil.which("bash")
    if bash is not None:
        _check_cache_hit_skips_execution(
            failures, bash, os.path.join(REPO, "interpreter-probe.sh")
        )


def check(failures):
    _check_load_missing_returns_empty(failures)
    _check_load_empty_file_returns_empty(failures)
    _check_atomic_write_preserves_sibling_and_cleans_up(failures)
    _check_atomic_write_bare_filename(failures)
    _check_atomic_write_file_mode_matches_plain_replace(failures)
    _check_load_valid_object(failures)
    _check_load_non_object_raises_value_error(failures)
    _check_load_malformed_json_raises_decode_error(failures)
    _check_atomic_write_creates_parent_and_round_trips(failures)
    _check_missing_required_scripts(failures)
    _check_desired_statusline_entries_shape(failures)
    _check_already_current_and_merge_round_trip(failures)
    _check_already_current_requires_every_piece(failures)
    _check_no_nudge_family_helpers(failures)
    _check_install_claude_removes_existing_nudge(failures)
    _check_install_antigravity_keeps_nudge(failures)
    _check_install_claude_follows_config_dir_variable(failures)
    _check_install_claude_normalizes_dot_dot_override(failures)
    _check_install_antigravity_smoke(failures)
    _check_installed_wrapper_resolves_shim(failures)
    _check_interpreter_probe_broken_py_fallback(failures)
    _check_interpreter_probe_cache_used_on_second_call(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print(
        "OK: settings_io load/atomic-write, the claude-family merge helpers, and "
        "install.py's end-to-end claude/antigravity smoke (incl. the sourced "
        "wrapper shim) all behave"
    )


if __name__ == "__main__":
    main()

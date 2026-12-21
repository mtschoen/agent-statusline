"""Verify statusline_lib/kimi.py's payload adapter: render_kimi_statusline's
single-line composition and its honest degradation on missing/null/wrong-typed
fields of Kimi Code CLI's camelCase payload (gitBranch null, contextTokens as
a string, model as an int, planMode as a string, zero maxContextTokens).

Same test shape as scripts/verify_qwen_adapter.py: count_active_sessions /
debounce_session_count are monkeypatched at the statusline_lib.kimi module
level (the names it imported into its own namespace) so this never touches
the live ~/.kimi-code or ~/.claude session-count/debounce state files.

Run from anywhere; imports from `agent-statusline` by path.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import statusline_lib.kimi as kimi_module
from statusline_lib.base import RESET
from statusline_lib.kimi import render_kimi_statusline
from statusline_lib.rendertimer import read_previous, record_render

# Passed as `render_suffix` to leave the REAL format_render_suffix in place,
# for the checks that must exercise the gate the formatter itself applies.
_REAL = object()


class _PatchedKimiSessions:
    """Swap statusline_lib.kimi's imported count_active_sessions /
    debounce_session_count / git_working_tree_cached / format_fable_quota
    names for fakes, so render_kimi_statusline's session-badge and
    working-tree-badge branches are exercised without touching real state
    files, the gitref cache, or the fable quota cache.

    `render_suffix` is the fake formatter's return value, except _REAL, which
    leaves the real formatter installed (a fake formatter bypasses the second
    gate the suffix passes through, so it cannot prove precedence)."""

    def __init__(
        self,
        n_sessions,
        git_stats=(0, 0, 0, 0),
        fable_summary="",
        render_suffix: object = "",
    ):
        self._n_sessions = n_sessions
        self._git_stats = git_stats
        self._fable_summary = fable_summary
        self._render_suffix = render_suffix
        self.suffix_calls = []
        self._originals = {}

    def __enter__(self):
        self._originals["count_active_sessions"] = kimi_module.count_active_sessions
        self._originals["debounce_session_count"] = kimi_module.debounce_session_count
        self._originals["git_working_tree_cached"] = kimi_module.git_working_tree_cached
        self._originals["format_fable_quota"] = kimi_module.format_fable_quota
        kimi_module.count_active_sessions = lambda cwd: self._n_sessions
        kimi_module.debounce_session_count = lambda raw_count, cwd: raw_count
        kimi_module.git_working_tree_cached = lambda cwd, state_dir=None: (
            self._git_stats
        )
        kimi_module.format_fable_quota = lambda: self._fable_summary
        self._originals["format_render_suffix"] = kimi_module.format_render_suffix
        if self._render_suffix is not _REAL:

            def fake_render_suffix(session_id=None, state_dir=None):
                self.suffix_calls.append((session_id, state_dir))
                return self._render_suffix

            kimi_module.format_render_suffix = fake_render_suffix
        return self

    def __exit__(self, *_exc_info):
        kimi_module.count_active_sessions = self._originals["count_active_sessions"]
        kimi_module.debounce_session_count = self._originals["debounce_session_count"]
        kimi_module.git_working_tree_cached = self._originals["git_working_tree_cached"]
        kimi_module.format_fable_quota = self._originals["format_fable_quota"]
        kimi_module.format_render_suffix = self._originals["format_render_suffix"]


def _render(
    payload,
    n_sessions=1,
    git_stats=(0, 0, 0, 0),
    fable_summary="",
    render_suffix: object = "",
    state_directory=None,
):
    with _PatchedKimiSessions(n_sessions, git_stats, fable_summary, render_suffix):
        return render_kimi_statusline(
            payload, "/tmp", "|", state_directory=state_directory
        )


def _check_full_payload(failures):
    """The exact contract sample from the kimi-code source (commit
    67dd03149): every field populated, default permissionMode, no plan mode."""
    payload = {
        "model": "K3",
        "cwd": "C:/path/to/project",
        "gitBranch": "main",
        "permissionMode": "manual",
        "planMode": False,
        "contextUsage": 12,
        "contextTokens": 1024,
        "maxContextTokens": 8192,
        "sessionId": "abc123def456",
        "version": "0.29.2",
    }
    line = _render(payload)
    if "\n" in line:
        failures.append(f"kimi renders exactly one line, got {line!r}")
    if "(main)" not in line:
        failures.append(f"line should show the payload's gitBranch, got {line!r}")
    if "[abc123de]" not in line:
        failures.append(f"line should show the 8-char session-id badge, got {line!r}")
    if "K3" not in line:
        failures.append(f"line should show the model badge, got {line!r}")
    if "1.0K" in line or "8.2K" in line:
        failures.append(
            f"kimi's built-in footer owns context, line 1 must not repeat it: {line!r}"
        )
    if "manual" in line:
        failures.append(f"the default permissionMode should be omitted, got {line!r}")
    if "PLAN" in line:
        failures.append(f"planMode false should not light the PLAN badge, got {line!r}")
    if "v0.29.2" not in line:
        failures.append(f"line should show the CLI-version badge, got {line!r}")


def _check_null_git_branch(failures):
    line = _render({"gitBranch": None, "sessionId": "abc"})
    if "(None)" in line or "(null)" in line:
        failures.append(f"null gitBranch must not render a branch, got {line!r}")


def _check_prefixed_session_id(failures):
    line = _render({"sessionId": "SeSsIoN_116bab1c-0b61-42a9-a46a-935024290d7c"})
    if "[116bab1c]" not in line:
        failures.append(f"kimi's session_ prefix should be omitted, got {line!r}")


def _check_missing_keys(failures):
    """An empty payload still renders the spinner/host/cwd prefix (the TUI's
    non-empty-first-line contract) with no ` | ` field section."""
    line = _render({})
    if "[" not in line:
        failures.append(f"empty payload should still render the prefix, got {line!r}")
    if " | " in line:
        failures.append(f"empty payload should have no field section, got {line!r}")


def _check_wrong_typed_fields(failures):
    """Every field wrong-typed at once: model as an int stringifies into the
    badge, contextTokens "x" degrades to 0, gitBranch as a list drops, and
    planMode as the string "false" must NOT light the badge (only a real
    boolean True counts)."""
    payload = {
        "model": 5,
        "gitBranch": [1, 2],
        "permissionMode": 7,
        "planMode": "false",
        "contextTokens": "x",
        "maxContextTokens": [8192],
        "sessionId": 42,
    }
    line = _render(payload)
    if "5" not in line:
        failures.append(f"int model should still render (stringified), got {line!r}")
    if "PLAN" in line:
        failures.append(f"string planMode must not light the badge, got {line!r}")
    if "[42]" not in line:
        failures.append(f"int sessionId should still badge (stringified), got {line!r}")


def _check_non_default_permission_modes(failures):
    line = _render({"permissionMode": "yolo"})
    if "yolo" not in line:
        failures.append(f"yolo permissionMode should render, got {line!r}")
    line = _render({"permissionMode": "auto"})
    if "auto" not in line:
        failures.append(f"auto permissionMode should render, got {line!r}")


def _check_plan_mode_true(failures):
    line = _render({"planMode": True})
    if "PLAN" not in line:
        failures.append(f"planMode true should light the PLAN badge, got {line!r}")


def _check_context_block_dropped(failures):
    """Kimi's built-in footer line 2 already renders context usage, so the
    in-house block is gone for every shape of the context fields."""
    for tokens, window in ((1024, 8192), (1024, 0), (0, 0), ("x", [8192])):
        line = _render({"contextTokens": tokens, "maxContextTokens": window})
        if "???" in line or " / " in line or "%" in line:
            failures.append(f"context block must not render, got {line!r}")


_SUFFIX = "ui 1.00ms peak 2.00ms"


class _TimingPreference:
    """Set STATUSLINE_RENDER_TIMING in the real environment, and the live
    prefs file either to `pref_value` (a real temp file) or to nothing at
    all, so the dev machine's own prefs never leaks into a check."""

    def __init__(self, value, pref_value=None):
        self._value = value
        self._pref_value = pref_value
        self._saved = {}
        self._prefs_file = None

    def __enter__(self):
        for name in ("STATUSLINE_RENDER_TIMING", "STATUSLINE_PREFS_PATH"):
            self._saved[name] = os.environ.get(name)
        if self._pref_value is None:
            os.environ["STATUSLINE_PREFS_PATH"] = os.path.join(
                os.devnull + ".missing", "prefs.json"
            )
        else:
            fd, path = tempfile.mkstemp(prefix="statusline-prefs-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"STATUSLINE_RENDER_TIMING": self._pref_value}, f)
            self._prefs_file = path
            os.environ["STATUSLINE_PREFS_PATH"] = path
        if self._value is None:
            os.environ.pop("STATUSLINE_RENDER_TIMING", None)
        else:
            os.environ["STATUSLINE_RENDER_TIMING"] = self._value
        return self

    def __exit__(self, *_exc_info):
        for name, original in self._saved.items():
            if original is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = original
        if self._prefs_file is not None:
            os.remove(self._prefs_file)


_SID = "abc123def456"


def _suffix_field(line):
    """The final ` | `-joined field, which is where the timing suffix sits."""
    return line.rsplit(" | ", 1)[-1]


def _check_render_suffix(failures):
    """The dim `ui Xms peak Yms` suffix ends line 1: on by default and when
    on, absent when the preference is off, absent when no timing exists, and
    keyed by the payload's session id and the caller's state directory. The
    on/off cases drive the REAL formatter over an isolated timing file,
    because the gate that decides them lives in rendertimer, not here -- a
    faked formatter would answer for the fake, not for the suffix. The real
    formatter dim-wraps its text, so those cases match the figure inside the
    last field rather than the bare string."""
    payload = {"sessionId": _SID, "model": "K3"}
    with tempfile.TemporaryDirectory() as state_directory:
        cold = os.path.join(state_directory, "no-timing-recorded")
        with _TimingPreference(None):
            record_render(2.0, _SID, state_dir=state_directory)
            record_render(1.0, _SID, state_dir=state_directory)
            line = _render(
                payload, render_suffix=_REAL, state_directory=state_directory
            )
            if _SUFFIX not in _suffix_field(line) or not line.endswith(RESET):
                failures.append(f"suffix should end line 1 by default, got {line!r}")
            line = _render(payload, render_suffix=_REAL, state_directory=cold)
            if "ui " in line:
                failures.append(f"no timing data must mean no suffix, got {line!r}")
        with _TimingPreference("1"):
            line = _render(
                payload, render_suffix=_REAL, state_directory=state_directory
            )
            if _SUFFIX not in _suffix_field(line):
                failures.append(
                    f"STATUSLINE_RENDER_TIMING=1 should show the suffix: {line!r}"
                )
        for off in ("0", "off", "false"):
            with _TimingPreference(off):
                line = _render(
                    payload, render_suffix=_REAL, state_directory=state_directory
                )
                if _SUFFIX in line:
                    failures.append(
                        f"timing off ({off}) must hide the suffix: {line!r}"
                    )
    with _TimingPreference(None):
        with _PatchedKimiSessions(1, render_suffix=_SUFFIX) as patched:
            render_kimi_statusline(payload, "/tmp", "|", state_directory="STATE")
        if patched.suffix_calls != [(_SID, "STATE")]:
            failures.append(f"suffix lookup keyed wrongly: {patched.suffix_calls!r}")
        line = _render({}, render_suffix=_SUFFIX)
        if not line.endswith(_SUFFIX):
            failures.append(f"suffix should render without a payload field: {line!r}")


def _check_render_suffix_pref_override(failures):
    """The live prefs file beats the inherited environment, through the REAL
    formatter and the REAL recording path over isolated files -- so a
    re-enable in ~/.claude/.statusline-prefs.json shows a figure the server
    is also still writing. A faked formatter cannot prove this: the gate it
    bypasses is the one that disagreed with the adapter's own."""
    payload = {"sessionId": _SID, "model": "K3"}
    with tempfile.TemporaryDirectory() as state_directory:
        with _TimingPreference(None):
            record_render(1.0, _SID, state_dir=state_directory)
        if read_previous(_SID, state_directory) != (1.0, 1.0):
            failures.append("fixture: the prior render should be recorded")

        # prefs on, inherited env off: the suffix renders.
        with (
            _TimingPreference("0", pref_value="1"),
            _PatchedKimiSessions(1, render_suffix=_REAL),
        ):
            line = render_kimi_statusline(
                payload, "/tmp", "|", state_directory=state_directory
            )
        if "ui 1.00ms peak 1.00ms" not in line:
            failures.append(f"a live on override must beat an inherited off: {line!r}")

        # The inverse: prefs off, inherited env on.
        with (
            _TimingPreference("1", pref_value="0"),
            _PatchedKimiSessions(1, render_suffix=_REAL),
        ):
            line = render_kimi_statusline(
                payload, "/tmp", "|", state_directory=state_directory
            )
        if "ui " in line:
            failures.append(f"a live off override must hide the suffix: {line!r}")

        # Recording follows the same authoritative gate: with the live prefs
        # back on over an inherited off, a new render is written, not left
        # stale at the figure recorded before the environment was set.
        with _TimingPreference("0", pref_value="1"):
            record_render(2.5, _SID, state_dir=state_directory)
        if read_previous(_SID, state_directory) != (2.5, 2.5):
            failures.append(
                "recording must resume after a live re-enable, got "
                f"{read_previous(_SID, state_directory)!r}"
            )


def _check_sessions_badge(failures):
    line = _render({"sessionId": "abc"}, n_sessions=3)
    if "[3 sessions]" not in line:
        failures.append(f"line should show the multi-session badge, got {line!r}")
    line = _render({"sessionId": "abc"}, n_sessions=1)
    if "sessions]" in line:
        failures.append(f"a single session should not badge, got {line!r}")


def _check_version_badge(failures):
    """Absent/blank/container versions render no badge; a payload-carried
    leading "v" is stripped so we never render "vv..."; numeric scalars
    stringify like the session-id badge does."""
    line = _render({})
    if " v" in line:
        failures.append(f"absent version should not badge, got {line!r}")
    line = _render({"version": "  "})
    if " v" in line:
        failures.append(f"blank version should not badge, got {line!r}")
    line = _render({"version": ["0", "29"]})
    if "['0'" in line or '["0"]' in line:
        failures.append(f"container version should drop, got {line!r}")
    line = _render({"version": "v1.2.3"})
    if "v1.2.3" not in line or "vv1.2.3" in line:
        failures.append(f"leading-v version should render once, got {line!r}")


def _check_working_tree_badge(failures):
    """The `+A -B ↑x ↓y` badge inside the branch parens: both sections,
    sync-only, diff-only, and all-zero (no badge, branch renders bare).
    Counts come from the patched git_working_tree_cached, so this exercises
    kimi.py's composition only -- the cache itself is verify_git_ref_cache's
    contract."""
    line = _render({"gitBranch": "main"}, git_stats=(2, 1, 58, 0))
    if "+2" not in line or "-1" not in line or "↑58" not in line:
        failures.append(f"line should show the full working-tree badge, got {line!r}")
    line = _render({"gitBranch": "main"}, git_stats=(0, 0, 0, 3))
    if "↓3" not in line or "+" in line:
        failures.append(f"sync-only stats should badge only the sync, got {line!r}")
    line = _render({"gitBranch": "main"}, git_stats=(5, 2, 0, 0))
    if "+5" not in line or "-2" not in line or "↑" in line or "↓" in line:
        failures.append(f"diff-only stats should badge only the diff, got {line!r}")
    line = _render({"gitBranch": "main"}, git_stats=(0, 0, 0, 0))
    if "(main)" not in line or "↑" in line or "+" in line:
        failures.append(f"zero stats must render the bare branch, got {line!r}")


def check(failures):
    _check_full_payload(failures)
    _check_null_git_branch(failures)
    _check_prefixed_session_id(failures)
    _check_missing_keys(failures)
    _check_wrong_typed_fields(failures)
    _check_non_default_permission_modes(failures)
    _check_plan_mode_true(failures)
    _check_context_block_dropped(failures)
    _check_render_suffix(failures)
    _check_render_suffix_pref_override(failures)
    _check_sessions_badge(failures)
    _check_version_badge(failures)
    _check_working_tree_badge(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print(
        "OK: statusline_lib/kimi.py's adapter renders Kimi's single-line "
        "statusline and survives missing/null/wrong-typed payload fields"
    )


if __name__ == "__main__":
    main()

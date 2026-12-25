"""Verify the Codex config.toml status-line preset merge."""

import io
import os
import sys
import tempfile
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import installer
import statusline_lib.codex_install as codex_install
from statusline_lib.codex_install import (
    CODEX_STATUS_LINE_ITEMS,
    CODEX_TERMINAL_TITLE_ITEMS,
    codex_config_current,
    merge_codex_config,
)

tomllib = codex_install.tomllib  # None below Python 3.11


def _check_no_toml_parser(failures):
    """Without tomllib (Python < 3.11) the merge must refuse clearly, not edit
    a config it cannot verify."""
    with mock.patch.object(codex_install, "tomllib", None):
        _expect_value_error(failures, "no tomllib", "", "needs Python 3.11+")


def _check_installer_refusal(failures):
    """Without tomllib the installer says what to run, in one line, and writes
    nothing."""
    for platform in ("codex", "kimi"):
        stderr = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}),
            mock.patch.object(codex_install, "tomllib", None),
            redirect_stderr(stderr),
        ):
            code = installer._install_toml_platform("/repo", False, platform)
            written = os.listdir(home)
        lines = stderr.getvalue().strip().splitlines()
        if code != 1 or written:
            failures.append(f"{platform} refusal: exit {code}, wrote {written}")
        if len(lines) != 1 or "python3.11" not in lines[0]:
            failures.append(f"{platform} refusal should be one line: {lines!r}")


def _expect_value_error(failures, label, text, message):
    try:
        merge_codex_config(text)
    except ValueError as exc:
        if message not in str(exc):
            failures.append(f"{label}: wrong error: {exc}")
    else:
        failures.append(f"{label}: expected ValueError")


def _check_preset_fields(failures):
    # Ids confirmed against openai/codex codex-rs/tui/src/bottom_pane/status_line_setup.rs
    # (StatusLineItem enum), 2026-07-11.
    richer_fields = {
        "pull-request-number",
        "total-input-tokens",
        "total-output-tokens",
        "permissions",
        "approval-mode",
        "fast-mode",
        "project-name",
        "context-window-size",
    }
    if not richer_fields.issubset(CODEX_STATUS_LINE_ITEMS):
        failures.append("preset: richer native telemetry fields are missing")
    # Deliberately excluded: thread-id is the full session UUID (too wide for
    # a footer); context-remaining duplicates context-used; reasoning
    # duplicates the suffix already carried by model-with-reasoning;
    # codex-version is static per install, not session telemetry;
    # raw-output is a rarely-toggled boolean; workspace-headline only
    # populates for Enterprise workspaces.
    excluded_fields = {
        "thread-id",
        "context-remaining",
        "reasoning",
        "codex-version",
        "raw-output",
        "workspace-headline",
    }
    present = excluded_fields & set(CODEX_STATUS_LINE_ITEMS)
    if present:
        failures.append(f"preset: deliberately-excluded fields present: {present}")


def _check_preset_order(failures):
    # Pins the full order, not just a handful of sentinels: the preset IS
    # the canonical list, so asserting the exact sequence is no more brittle
    # than a subset check and catches any accidental reordering. Mirrors
    # this project's own line-2 rendering philosophy (statusline.py
    # _render_line2): model, then directory/git, then context usage, then
    # tokens, then rate limits, with session/mode metadata last.
    expected = (
        "run-state",
        "model-with-reasoning",
        "current-dir",
        "project-name",
        "git-branch",
        "branch-changes",
        "pull-request-number",
        "context-used",
        "context-window-size",
        "used-tokens",
        "total-input-tokens",
        "total-output-tokens",
        "five-hour-limit",
        "weekly-limit",
        "permissions",
        "approval-mode",
        "fast-mode",
        "thread-title",
        "task-progress",
    )
    if expected != CODEX_STATUS_LINE_ITEMS:
        failures.append(
            f"preset: order does not match the expected philosophy sequence: "
            f"got {CODEX_STATUS_LINE_ITEMS}, expected {expected}"
        )


def _check_array_guard(failures):
    try:
        codex_install._array_value_end("[", 0, 1)
    except ValueError as exc:
        if "end of a status_line array" not in str(exc):
            failures.append(f"array guard: wrong error: {exc}")
    else:
        failures.append("array guard: unterminated array should fail")


def _check_empty_config(failures):
    empty = merge_codex_config("")
    empty_data = tomllib.loads(empty)
    if tuple(empty_data["tui"]["status_line"]) != CODEX_STATUS_LINE_ITEMS:
        failures.append("empty config: preset was not appended")
    if not codex_config_current(empty):
        failures.append("empty config: merged result should be current")


def _check_section_merge_preserves_siblings(failures):
    existing = (
        'model = "gpt-5.5"\r\n'
        "\r\n"
        "[tui] # preserve this section\r\n"
        "animations = false\r\n"
        "status_line = [\r\n"
        '  ["nested legacy"], # comment with ]\r\n'
        "  'single quoted',\r\n"
        '  "escaped \\" value",\r\n'
        "] # old preset\r\n"
        "status_line_use_colors = false\r\n"
        "\r\n"
        "[history]\r\n"
        'persistence = "none"\r\n'
    )
    merged = merge_codex_config(existing)
    data = tomllib.loads(merged)
    if data["model"] != "gpt-5.5" or data["history"]["persistence"] != "none":
        failures.append("section merge: unrelated settings changed")
    if data["tui"]["animations"] is not False:
        failures.append("section merge: sibling tui setting changed")
    if "\r\n" not in merged or "nested legacy" in merged:
        failures.append("section merge: line endings or old array not replaced")


def _check_dotted_form(failures):
    dotted = (
        'tui.status_line = "legacy"\n'
        "tui.status_line_use_colors = false\n"
        'model = "gpt-5.5"\n'
    )
    dotted_merged = merge_codex_config(dotted)
    if "tui.status_line = [" not in dotted_merged:
        failures.append("dotted merge: dotted form was not retained")
    if not codex_config_current(dotted_merged):
        failures.append("dotted merge: result should be current")


def _check_nested_child_table(failures):
    nested = (
        '[tui.model_availability_nux]\n"gpt-5.5" = 4\n\n'
        '[history]\npersistence = "save-all"\n'
    )
    nested_merged = merge_codex_config(nested)
    nested_data = tomllib.loads(nested_merged)
    if nested_data["tui"]["model_availability_nux"]["gpt-5.5"] != 4:
        failures.append("nested table: existing child setting changed")
    if not codex_config_current(nested_merged):
        failures.append("nested table: parent [tui] preset was not appended")


def _check_no_tui_anywhere(failures):
    """A config with zero mention of tui (no [tui], no tui.* dotted keys, no
    [tui.child] table) must get a fresh [tui] section appended."""
    plain = 'model = "gpt-5.5"\n\n[history]\npersistence = "save-all"\n'
    merged = merge_codex_config(plain)
    data = tomllib.loads(merged)
    if data["model"] != "gpt-5.5" or data["history"]["persistence"] != "save-all":
        failures.append("no-tui config: unrelated settings changed")
    if not codex_config_current(merged):
        failures.append("no-tui config: preset was not appended")


def _check_missing_colors_not_current(failures):
    if codex_config_current('[tui]\nstatus_line = ["model"]\n'):
        failures.append("current check: missing color preference reported current")


def _check_invalid_toml_error(failures):
    _expect_value_error(failures, "invalid", "[tui\n", "invalid TOML")


def _check_inline_table_error(failures):
    _expect_value_error(
        failures,
        "inline table",
        "tui = { animations = false }\n",
        "unsupported inline-table form",
    )


def _check_integrity_guard(failures):
    real_settings_text = codex_install._settings_text
    try:
        codex_install._settings_text = lambda _newline, dotted=False, keys=(): (
            f'{"tui." if dotted else ""}status_line = ["model"]\n'
        )
        _expect_value_error(
            failures,
            "integrity guard",
            "[tui]\n",
            "did not retain the Codex status-line settings",
        )
    finally:
        codex_install._settings_text = real_settings_text


def _check_idempotent_merge(failures):
    """An already configured footer remains byte-identical on every merge."""
    existing = (
        'model = "gpt-5.5"\n'
        "\n"
        "[tui]\n"
        "animations = false\n"
        'status_line = ["model", "current-dir"]\n'
        "status_line_use_colors = false\n"
        "\n"
        "[history]\n"
        'persistence = "none"\n'
    )
    once = merge_codex_config(existing)
    twice = merge_codex_config(once)
    if once != twice:
        failures.append("idempotency: second merge produced different bytes")


def _check_trailing_content_after_tui(failures):
    """[tui] immediately followed by a [tui.child] sub-table (not a sibling
    top-level table) must bound [tui]'s content at the child header, not
    swallow it. [tui] itself carries no status_line/status_line_use_colors
    of its own -- only the child table does, as a decoy -- because
    `_assignment_span` only strips the *first* match of each key
    (`re.search`, not `re.findall`): if a real preset key were also present
    directly under [tui], it would always win that first-match race and the
    decoy would never be reached regardless of how wrong the bounds are,
    making the test blind to the exact bug it's meant to catch. With no
    competing match under [tui], a `_table_bounds` bug that widens [tui]'s
    content window past the child header (e.g. treating only undotted
    headers as boundaries, or defaulting to end-of-file) makes the decoy the
    first and only match in range, so the assignment stripper deletes it
    even though it lives inside a different table."""
    text = (
        "[tui]\n"
        "animations = false\n"
        "show_tooltips = true\n"
        "\n"
        "[tui.model_availability_nux]\n"
        '"gpt-5.5" = 1\n'
        'status_line_use_colors = "decoy-should-survive"\n'
        "\n"
        "[history]\n"
        'persistence = "none"\n'
    )
    merged = merge_codex_config(text)
    data = tomllib.loads(merged)
    if data["tui"]["animations"] is not False:
        failures.append("trailing content: leading sibling key changed")
    if data["tui"]["show_tooltips"] is not True:
        failures.append("trailing content: trailing sibling key changed")
    if data["tui"]["model_availability_nux"]["gpt-5.5"] != 1:
        failures.append("trailing content: child table under [tui] changed")
    child_decoy = data["tui"]["model_availability_nux"].get("status_line_use_colors")
    if child_decoy != "decoy-should-survive":
        failures.append(
            "trailing content: [tui] bounds swallowed the child table's own "
            f"status_line_use_colors key (got {child_decoy!r})"
        )
    if data["history"]["persistence"] != "none":
        failures.append("trailing content: table after the child table changed")
    if not codex_config_current(merged):
        failures.append("trailing content: preset was not retained")


def _check_no_trailing_newline(failures):
    """The status_line_use_colors assignment being merged away is itself the
    literal last bytes of the file, with no trailing newline. This is the
    only way to exercise `_assignment_span`'s EOF branch
    (`line_end < 0` -> span ends at `end`, not `line_end + 1`): if any
    content follows the assignment on a later line, `text.find("\\n", ...)`
    always finds that line's terminator and the branch is never taken."""
    text = (
        'model = "gpt-5.5"\n'
        "\n"
        "[tui]\n"
        "animations = false\n"
        'status_line = ["model"]\n'
        'status_line_use_colors = "invalid"'
    )
    merged = merge_codex_config(text)
    data = tomllib.loads(merged)
    if data["model"] != "gpt-5.5":
        failures.append("no trailing newline: unrelated setting changed")
    if data["tui"]["animations"] is not False:
        failures.append("no trailing newline: leading sibling key changed")
    if not codex_config_current(merged):
        failures.append("no trailing newline: preset was not retained")


def _check_custom_footer_preserved(failures):
    for existing in (
        '[tui]\nstatus_line = ["context-remaining", "weekly-limit"] # owner order\nstatus_line_use_colors = false\nterminal_title = ["spinner"]\n',
        'tui.status_line = ["context-remaining", "future-item"]\ntui.status_line_use_colors = true\ntui.terminal_title = []\n',
        "[tui]\nstatus_line = []\nstatus_line_use_colors = false\nterminal_title = []\n",
    ):
        if merge_codex_config(existing) != existing:
            failures.append("custom footer: existing settings or formatting changed")
        if not codex_config_current(existing):
            failures.append("custom footer: valid owner settings reported stale")


def _check_partial_footer_preserved(failures):
    cases = (
        ('[tui]\nstatus_line = ["context-remaining"]\n', ["context-remaining"], True),
        ('tui.status_line = ["context-remaining"]\n', ["context-remaining"], True),
        (
            "[tui]\nstatus_line_use_colors = false\n",
            list(CODEX_STATUS_LINE_ITEMS),
            False,
        ),
        ("tui.status_line_use_colors = false\n", list(CODEX_STATUS_LINE_ITEMS), False),
        (
            '[tui]\nstatus_line = ["context-remaining"]\nstatus_line_use_colors = "invalid"\n',
            ["context-remaining"],
            True,
        ),
        (
            '[tui]\nstatus_line = ["context-remaining"]\nstatus_line_use_colors = 1\n',
            ["context-remaining"],
            True,
        ),
        (
            "[tui]\nstatus_line = [1]\nstatus_line_use_colors = false\n",
            list(CODEX_STATUS_LINE_ITEMS),
            False,
        ),
    )
    for existing, expected_items, expected_colors in cases:
        merged = merge_codex_config(existing)
        tui = tomllib.loads(merged)["tui"]
        if (
            tui["status_line"] != expected_items
            or tui["status_line_use_colors"] is not expected_colors
        ):
            failures.append(
                "partial footer: valid preference lost or default not seeded"
            )
        if merge_codex_config(merged) != merged:
            failures.append("partial footer: repair was not idempotent")


def _check_terminal_title_preset(failures):
    # Vocabulary from openai/codex title_setup.rs (TerminalTitleItem enum),
    # 2026-11-06. It differs from the status_line one, so status_line-only ids
    # must never leak into the title preset.
    valid_ids = {
        "app-name",
        "project-name",
        "current-dir",
        "activity",
        "run-state",
        "thread-name",
        "thread-title",
        "git-branch",
        "context-remaining",
        "context-used",
        "five-hour-limit",
        "weekly-limit",
        "codex-version",
        "used-tokens",
        "total-input-tokens",
        "total-output-tokens",
        "thread-credits",
        "estimated-thread-cost",
        "thread-id",
        "fast-mode",
        "daybreak",
        "model",
        "model-with-reasoning",
        "reasoning",
        "task-progress",
    }
    unknown = set(CODEX_TERMINAL_TITLE_ITEMS).difference(valid_ids)
    if unknown:
        failures.append(f"terminal title preset: ids outside upstream enum: {unknown}")
    if len(set(CODEX_TERMINAL_TITLE_ITEMS)) != len(CODEX_TERMINAL_TITLE_ITEMS):
        failures.append("terminal title preset: duplicate ids")


def _check_terminal_title_seeded(failures):
    seeded = list(CODEX_TERMINAL_TITLE_ITEMS)
    footer = 'status_line = ["model"]\nstatus_line_use_colors = false\n'
    dotted_footer = 'tui.status_line = ["model"]\ntui.status_line_use_colors = false\n'
    cases = (
        ("empty", "", False),
        ("no tui", 'model = "gpt-5.5"\n', False),
        ("section missing title", "[tui]\n" + footer, False),
        ("invalid title", "[tui]\n" + footer + "terminal_title = [1]\n", False),
        ("scalar title", "[tui]\n" + footer + 'terminal_title = "project"\n', False),
        ("dotted missing title", dotted_footer + 'model = "gpt-5.5"\n', True),
        ("dotted invalid title", dotted_footer + 'tui.terminal_title = "x"\n', True),
    )
    for label, text, dotted in cases:
        merged = merge_codex_config(text)
        data = tomllib.loads(merged)
        if data["tui"]["terminal_title"] != seeded:
            failures.append(f"terminal title ({label}): preset was not seeded")
        if ("tui.terminal_title = [" in merged) != dotted:
            failures.append(f"terminal title ({label}): wrong key form")
        if not codex_config_current(merged):
            failures.append(f"terminal title ({label}): result should be current")
        if merge_codex_config(merged) != merged:
            failures.append(f"terminal title ({label}): second merge not idempotent")
    if codex_config_current("[tui]\n" + footer.replace("false", "true")):
        failures.append("terminal title: missing title reported current")


def _check_terminal_title_preserved(failures):
    footer = 'status_line = ["model"]\nstatus_line_use_colors = true\n'
    owner_titles = (
        "[tui]\n"
        + footer
        + 'terminal_title = [\n  "thread-name", # owner order\n  "future-item",\n]\n',
        'tui.status_line = ["model"]\ntui.status_line_use_colors = true\n'
        'tui.terminal_title = ["spinner"]\n',
        "[tui]\n" + footer + "terminal_title = []\n",
    )
    for existing in owner_titles:
        if merge_codex_config(existing) != existing:
            failures.append("terminal title: valid owner array was modified")
    only_title = '[tui]\nterminal_title = ["spinner", "git-branch"]\n'
    tui = tomllib.loads(merge_codex_config(only_title))["tui"]
    if tui["terminal_title"] != ["spinner", "git-branch"]:
        failures.append("terminal title: owner order lost when footer is seeded")
    if tui["status_line"] != list(CODEX_STATUS_LINE_ITEMS):
        failures.append("terminal title: footer was not seeded beside owner title")


def check(failures):
    _check_terminal_title_preset(failures)
    _check_terminal_title_seeded(failures)
    _check_terminal_title_preserved(failures)
    _expect_value_error(
        failures,
        "multiline string decoy",
        '[tui]\nnote = """\nstatus_line_use_colors = false\n"""\nstatus_line = ["custom"]\n',
        "changed unrelated TOML settings",
    )
    _check_custom_footer_preserved(failures)
    _check_partial_footer_preserved(failures)
    _expect_value_error(failures, "scalar tui", 'tui = "invalid"\n', "must be a table")
    try:
        codex_config_current('tui = "invalid"\n')
    except ValueError as error:
        if "must be a table" not in str(error):
            failures.append(f"current check: wrong scalar tui error: {error}")
    else:
        failures.append("current check: scalar tui should raise ValueError")
    _check_preset_fields(failures)
    _check_preset_order(failures)
    _check_array_guard(failures)
    _check_empty_config(failures)
    _check_section_merge_preserves_siblings(failures)
    _check_dotted_form(failures)
    _check_nested_child_table(failures)
    _check_no_tui_anywhere(failures)
    _check_missing_colors_not_current(failures)
    _check_invalid_toml_error(failures)
    _check_inline_table_error(failures)
    _check_integrity_guard(failures)
    _check_idempotent_merge(failures)
    _check_trailing_content_after_tui(failures)
    _check_no_trailing_newline(failures)


def main():
    failures = []
    _check_no_toml_parser(failures)
    _check_installer_refusal(failures)
    if tomllib is not None:
        check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Codex native status-line preset merges idempotently into config.toml")


if __name__ == "__main__":
    main()

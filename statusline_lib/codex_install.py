"""Codex CLI status-line preset and config.toml merge helpers.

Codex owns its TUI footer and accepts an ordered list of built-in item IDs; it
does not invoke an external command with a JSON payload.  These helpers install
the closest native equivalent while preserving unrelated config text.

The merge is regex-based text surgery, not a real TOML writer -- it never
builds an AST, so it cannot express structural edits a hand-rolled parser
could (e.g. reformatting an existing status_line array in place rather than
replacing it wholesale). It IS a real bracket/quote/comment scanner
(`_array_value_end`), correctly handling TOML's basic vs literal string
quoting rules (only double-quoted strings support backslash escapes;
single-quoted literal strings do not) and nested arrays -- verified against
multi-line arrays, inline comments, CRLF, and adversarial cases like
triple-quoted strings. Its actual safety net is `merge_codex_config`
re-parsing the merged text through `tomllib` and checking that the full parsed
config matches the original with only seeded footer and title defaults: a
scanner miscount fails loudly with `ValueError` rather than silently
corrupting the user's config.
"""

import importlib
import re
import sys

# tomllib is stdlib only from Python 3.11. Below that the Codex and Kimi
# installers cannot read or verify a config, so _parse_config refuses with a
# clear error rather than editing a TOML file blind. Everything else in the
# package runs on 3.9.
tomllib = importlib.import_module("tomllib") if sys.version_info >= (3, 11) else None

CODEX_STATUS_LINE_ITEMS = (
    # Order mirrors this project's own line-2 rendering philosophy
    # (statusline.py _render_line2): model, then directory/git, then context
    # usage, then tokens, then rate limits, with session/mode metadata last.
    # Ids confirmed against openai/codex codex-rs/tui/src/bottom_pane/
    # status_line_setup.rs (StatusLineItem enum), 2026-07-11.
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

# tui.terminal_title is a second ordered array with its OWN vocabulary (the
# TerminalTitleItem enum), not the status_line one: it has no branch-changes,
# pull-request-number or permissions, but adds activity, thread-name and model.
# Ids confirmed against openai/codex codex-rs/tui/src/bottom_pane/
# title_setup.rs (TerminalTitleItem enum), 2026-11-06. Upstream's own default
# is activity + thread-name + project-name; this keeps the first and last, adds
# the branch and model, and skips thread-name because a title bar is narrow.
CODEX_TERMINAL_TITLE_ITEMS = (
    "activity",
    "project-name",
    "git-branch",
    "model-with-reasoning",
)

_SEEDED_KEYS = ("status_line", "status_line_use_colors", "terminal_title")

_TABLE_HEADER = re.compile(
    r"(?m)^[ \t]*\[(?!\[)([^\]\r\n]+)\][ \t]*(?:#.*)?(?:\r?\n|$)"
)


def _parse_config(text):
    if tomllib is None:
        raise ValueError(
            "reading TOML needs Python 3.11+ (tomllib); this interpreter is "
            + ".".join(str(part) for part in sys.version_info[:3])
            + ". Re-run install.py with Python 3.11+ for this platform"
        )
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"invalid TOML: {exc}") from exc


def _newline(text):
    return "\r\n" if "\r\n" in text else "\n"


def _array_text(newline, name, ids):
    items = "".join(f'  "{item}",{newline}' for item in ids)
    return f"{name} = [{newline}{items}]{newline}"


def _settings_text(newline, dotted=False, keys=_SEEDED_KEYS):
    prefix = "tui." if dotted else ""
    settings = {
        "status_line": _array_text(
            newline, f"{prefix}status_line", CODEX_STATUS_LINE_ITEMS
        ),
        "status_line_use_colors": f"{prefix}status_line_use_colors = true{newline}",
        "terminal_title": _array_text(
            newline, f"{prefix}terminal_title", CODEX_TERMINAL_TITLE_ITEMS
        ),
    }
    return "".join(settings[key] for key in keys)


def _table_bounds(text, name):
    headers = list(_TABLE_HEADER.finditer(text))
    for index, match in enumerate(headers):
        table_name = match.group(1).strip().strip("'\"")
        if table_name == name:
            end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
            return match.end(), end
    return None


def _array_value_end(text, start, limit):
    depth = 0
    quote = None
    escaped = False
    comment = False
    for index in range(start, limit):
        char = text[index]
        if comment:
            if char == "\n":
                comment = False
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif quote == '"' and char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "#":
            comment = True
        elif char in "'\"":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return index + 1
    raise ValueError("could not find the end of a status_line array")


def _assignment_span(text, key, start, end):
    assignment = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=").search(
        text, start, end
    )
    if assignment is None:
        return None
    value_start = assignment.end()
    while value_start < end and text[value_start] in " \t\r\n":
        value_start += 1
    value_end = (
        _array_value_end(text, value_start, end)
        if value_start < end and text[value_start] == "["
        else value_start
    )
    line_end = text.find("\n", value_end, end)
    return assignment.start(), end if line_end < 0 else line_end + 1


def _without_assignments(text, keys, start, end):
    spans = [
        span
        for key in keys
        if (span := _assignment_span(text, key, start, end)) is not None
    ]
    for span_start, span_end in sorted(spans, reverse=True):
        text = text[:span_start] + text[span_end:]
    return text, spans


def _merge_unchecked(text, keys):
    newline = _newline(text)
    section = _table_bounds(text, "tui")
    if section is not None:
        content_start, content_end = section
        text, _spans = _without_assignments(text, keys, content_start, content_end)
        separator = (
            "" if content_start == 0 or text[content_start - 1] == "\n" else newline
        )
        return (
            text[:content_start]
            + separator
            + _settings_text(newline, keys=keys)
            + text[content_start:]
        )

    dotted_keys = tuple(f"tui.{key}" for key in keys)
    text_without, _removed = _without_assignments(text, dotted_keys, 0, len(text))
    spans = [
        span
        for key in (f"tui.{seeded}" for seeded in _SEEDED_KEYS)
        if (span := _assignment_span(text, key, 0, len(text))) is not None
    ]
    if spans:
        insertion = min(span[0] for span in spans)
        return (
            text_without[:insertion]
            + _settings_text(newline, dotted=True, keys=keys)
            + text_without[insertion:]
        )

    inline_tui_keys = ("tui", '"tui"', "'tui'")
    if any(
        _assignment_span(text, key, 0, len(text)) is not None for key in inline_tui_keys
    ):
        raise ValueError(
            "the existing tui value uses an unsupported inline-table form; "
            "convert it to a [tui] section first"
        )
    separator = "" if not text or text.endswith(("\n", "\r")) else newline
    blank = "" if not text.strip() else newline
    return (
        text
        + separator
        + blank
        + f"[tui]{newline}"
        + _settings_text(newline, keys=keys)
    )


def _valid_items(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def merge_codex_config(text):
    """Seed missing/invalid footer and title settings, preserving valid owner ones."""
    expected_configuration = _parse_config(text)
    original = expected_configuration.get("tui") or {}
    if not isinstance(original, dict):
        raise ValueError("Codex tui must be a table")
    items = original.get("status_line")
    colors = original.get("status_line_use_colors")
    title = original.get("terminal_title")
    expected = {
        "status_line": items if _valid_items(items) else list(CODEX_STATUS_LINE_ITEMS),
        "status_line_use_colors": colors if isinstance(colors, bool) else True,
        "terminal_title": (
            title if _valid_items(title) else list(CODEX_TERMINAL_TITLE_ITEMS)
        ),
    }
    keys = tuple(
        key
        for key, valid in (
            ("status_line", _valid_items(items)),
            ("status_line_use_colors", isinstance(colors, bool)),
            ("terminal_title", _valid_items(title)),
        )
        if not valid
    )
    if not keys:
        return text
    merged = _merge_unchecked(text, keys)
    parsed = _parse_config(merged)
    tui = parsed.get("tui") or {}
    if any(tui.get(key) != value for key, value in expected.items()):
        raise ValueError("merged TOML did not retain the Codex status-line settings")
    expected_configuration["tui"] = {**original, **expected}
    if parsed != expected_configuration:
        raise ValueError("merged TOML changed unrelated TOML settings")
    return merged


def codex_config_current(text):
    """Return whether valid footer items, an explicit color preference and valid
    terminal title items all exist."""
    parsed = _parse_config(text)
    tui = parsed.get("tui") or {}
    if not isinstance(tui, dict):
        raise ValueError("Codex tui must be a table")
    return (
        _valid_items(tui.get("status_line"))
        and isinstance(tui.get("status_line_use_colors"), bool)
        and _valid_items(tui.get("terminal_title"))
    )

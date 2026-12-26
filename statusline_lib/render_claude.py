"""Claude Code and Antigravity CLI status-line render: line 1 (host, cwd,
git ref, session-id badge, turn count, session title), line 2 (the
compact-mode orchestration around render_line2), and line 3 (Remote Control,
session timing, weekly-quota exhaustion, teammates, live beacon, previous-render
suffix).

Extracted from statusline.py so the resident server can render this
harness without importing the entry script. See statusline.py's module
docstring for the overall layout this produces.
"""

import os

from statusline_lib import (
    ORANGE,
    RED,
    RESET,
    app_dir,
    count_active_sessions,
    debounce_session_count,
    format_agent_state,
    format_beacon,
    format_calibrated_eta,
    format_cost_with_subagents,
    format_day_budget,
    format_lines,
    format_model_badge,
    format_session_timing,
    format_teammates,
    format_turn_count,
    hostname,
    is_local_mode,
    pref_bool,
    resolve_flags,
    spinner_frame,
    terminal_columns,
    visible_width,
    weekly_exhaustion,
)
from statusline_lib.agy import (
    agy_quota_to_rate_limits,
    agy_quota_to_utilization_windows,
    format_agy_metadata_tags,
    format_agy_subagents,
    resolve_agy_model,
)
from statusline_lib.agy_transcript import resolve_agy_transcript_path
from statusline_lib.badge import ctx_window_for_model
from statusline_lib.beacon import _find_session_jsonl
from statusline_lib.gitref import _git_ref_raw_cached
from statusline_lib.quota_history import record_weekly_rate_limits
from statusline_lib.remote_control import format_remote_control
from statusline_lib.render_line2 import Line2Inputs, hide_cost, render_line2
from statusline_lib.rendertimer import format_render_suffix
from statusline_lib.utilization_log import capture_utilization_samples

_GIT_HASH_COLOR = "\x1b[38;5;137m"  # muted tan - distinct from the blue session badge
_HOST_COLOR = "\x1b[38;5;96m"  # muted mauve - distinct from the tan hash and blue badge


def _git_ref(cwd, state_directory=None):
    """Render the git ref as `branch:hash` (e.g. `main:abc123`) so the commit
    hash is visually distinct from the session-id badge on line 1. The hash is
    tinted a muted tan while the branch keeps the default colour. On a detached
    HEAD there is no branch, so just the short hash is shown."""
    if not cwd:
        return ""
    branch, short_hash = _git_ref_raw_cached(cwd, state_directory)
    tinted_hash = f"{_GIT_HASH_COLOR}{short_hash}{RESET}" if short_hash else ""
    if branch and tinted_hash:
        return f"{branch}:{tinted_hash}"
    return branch or tinted_hash


# Desaturated teal (256-color 66, #5f8787): when the session has cd'd away
# from its launch dir, the relative hop is rendered in this muted teal so the
# fixed "home" stays the visual anchor and the move reads as secondary.
_CWD_REL_COLOR = "\x1b[38;5;66m"


def _format_cwd(home, current):
    """Render the session's launch dir as the stable anchor, appending the
    current working dir as a desaturated-teal relative hop when it has moved.

    Claude Code's payload carries both: workspace.project_dir is fixed at
    launch while workspace.current_dir follows shell `cd`. Anchoring on home
    keeps the statusline readable even after the session wanders.
    """
    if not home:
        return current
    if not current or os.path.normcase(os.path.normpath(home)) == os.path.normcase(
        os.path.normpath(current)
    ):
        return home
    try:
        relative = os.path.relpath(current, home)
    except ValueError:
        # Different drive on Windows: no relative path exists.
        relative = None
    # A leading ".." means the session has stepped out above home; a relative
    # path there is more confusing than helpful, so show the absolute dir.
    # Nested moves get a leading "./" (os.sep keeps it native: ".\" on Windows,
    # "./" on POSIX) so the hop reads unambiguously as relative-to-home.
    if relative is None or relative.startswith(".."):
        hop = current
    else:
        hop = f".{os.sep}{relative}"
    return f"{home} {_CWD_REL_COLOR}[{hop}]{RESET}"


def _line1(
    d,
    cwd,
    cwd_display,
    spinner,
    terminal_width_hint=None,
    turns_summary="",
    state_directory=None,
    session_count=None,
):
    host = f"{_HOST_COLOR}{hostname()}{RESET}"
    line1 = (
        f"{spinner} {ORANGE}LOCAL{RESET} [{host}] {cwd_display}"
        if is_local_mode()
        else f"{spinner} [{host}] {cwd_display}"
    )
    # Suppress the brief 2-process overlap during a session restart (old process
    # still winding down as the new one starts) -- only badge a sustained count.
    active_session_count = (
        count_active_sessions(cwd) if session_count is None else session_count
    )
    n_sessions = debounce_session_count(active_session_count, cwd)
    if n_sessions >= 2:
        line1 = f"{line1} {RED}[{n_sessions} sessions]{RESET}"
    ref = _git_ref(cwd, state_directory)
    if ref:
        line1 = f"{line1} ({ref})"
    # Antigravity CLI only: a muted [glyph state] tag from its `agent_state`
    # field. "" (thus a no-op) on every other harness, which carries no such
    # field.
    state_tag = format_agent_state(d.get("agent_state"))
    if state_tag:
        line1 = f"{line1} {state_tag}"
    agy_tags = format_agy_metadata_tags(d)
    if agy_tags:
        line1 = f"{line1} {agy_tags}"
    session_id = d.get("session_id") or d.get("conversation_id")
    session_name = (
        d.get("session_name")
        or d.get("session_title")
        or d.get("conversation_title")
        or d.get("title")
    )
    line1 = _append_session_id(line1, session_id)
    line1 = _append_turn_count(line1, turns_summary)
    return _append_session_name(line1, session_name, terminal_width_hint)


# Muted grey so the session title reads as a secondary label, not a headline.
_SESSION_NAME_COLOR = "\x1b[38;5;245m"
_SESSION_NAME_MAX = 58
# Shorten the session UUID to its first hex group - enough to disambiguate
# concurrent sessions without eating line-1 width.
_SESSION_ID_COLOR = "\x1b[38;5;67m"  # muted steel blue
_SESSION_ID_LEN = 8


def _append_session_id(line1, session_id):
    """Append a short session-id hash in brackets after the path/branch.
    Unconditional - it is tiny and useful for matching a statusline to a
    transcript file, so unlike the session title it is not width-gated."""
    sid = str(session_id or "").strip()
    if not sid:
        return line1
    return f"{line1} {_SESSION_ID_COLOR}[{sid[:_SESSION_ID_LEN]}]{RESET}"


def _append_turn_count(line1, turns_summary):
    """Append the session turn counter (`N turns`, or `N steps` when the
    transcript carried no user entries) after the session-id badge. Like the
    id badge it is tiny and unconditional: not width-gated, unlike the title.
    "" when the walk produced no turn data (missing transcript) - a no-op."""
    if not turns_summary:
        return line1
    return f"{line1} {turns_summary}"


def _append_session_name(line1, session_name, terminal_width_hint=None):
    """Append the auto-generated session title after the path/branch, but only
    when it fits. Width comes from `$COLUMNS` (the same source line 2 uses),
    falling back to `terminal_width_hint` (Antigravity CLI's payload-carried
    width) when unset; if neither is available we append best-effort. The
    title is the first thing to yield - it is a nicety, never worth pushing
    the path off screen - so on a known-too-narrow terminal it is dropped
    entirely. Long titles are clipped to keep line 1 bounded even when width
    is unknown."""
    name = str(session_name or "").strip()
    if not name:
        return line1
    if len(name) > _SESSION_NAME_MAX:
        name = name[: _SESSION_NAME_MAX - 1] + "…"
    segment = f" {_SESSION_NAME_COLOR}{name}{RESET}"
    cols = terminal_columns(terminal_width_hint)
    if cols is not None and visible_width(line1) + visible_width(segment) > cols:
        return line1
    return f"{line1}{segment}"


def _beacon_line(session_id):
    # STATUSLINE_BEACON (default on) gates the whole beacon row -- the live
    # `⏱ turn ...` column AND the calibrated-ETA tail. It only suppresses
    # RENDERING; the agent still emits <progress-beacon> blocks into the
    # transcript, so flipping it back on resumes mid-lifecycle.
    if not pref_bool("STATUSLINE_BEACON", default=True):
        return None
    beacon_summary, beacon_dict = (
        format_beacon(session_id) if session_id else (None, None)
    )
    if not beacon_summary:
        return None
    if beacon_dict and (beacon_dict.get("eta_seconds") or 0) > 0:
        calibrated = format_calibrated_eta(beacon_dict["eta_seconds"])
        if calibrated:
            return f"{beacon_summary}  ·  {calibrated}"
    return beacon_summary


def context_usage(payload, model_id=""):
    """(context_used, window_size, current_usage) from context_window.

    Anchored on token counts rather than the payload's used_percentage, which
    rounds to whole percent (10K tokens of slop on a 1M window)."""
    context_window = payload.get("context_window") or {}
    raw_size = context_window.get("context_window_size")
    if (
        isinstance(raw_size, (int, float))
        and not isinstance(raw_size, bool)
        and 1 <= raw_size < float("inf")
    ):
        window_size = int(raw_size)
    elif payload.get("product") == "antigravity":
        effective_model = model_id or (payload.get("model") or {}).get("id") or ""
        window_size = ctx_window_for_model(effective_model)
    else:
        window_size = 200_000
    current_usage = context_window.get("current_usage") or {}
    context_used = (
        (current_usage.get("input_tokens") or 0)
        + (current_usage.get("cache_creation_input_tokens") or 0)
        + (current_usage.get("cache_read_input_tokens") or 0)
    )
    return context_used, window_size, current_usage


def transcript_path_for(payload):
    """The session transcript path: the payload's own field when it exists on
    disk, else Antigravity path repair or filename scan by session id."""
    path = payload.get("transcript_path") or ""
    if path and os.path.isfile(path):
        return path
    session_id = payload.get("session_id") or payload.get("conversation_id") or ""
    repaired = resolve_agy_transcript_path(path, session_id)
    if repaired:
        return repaired
    if session_id:
        return _find_session_jsonl(session_id) or path
    return path


def _resolve_cost_summary(cost, walk, is_agy):
    """Build line-2 cost summary from payload `cost` and transcript `walk`,
    honoring explicit zero `total_usd` / `subagent_usd` rather than treating
    zero as omitted."""
    payload_total = cost.get("total_cost_usd")
    if payload_total is None:
        payload_total = cost.get("total_usd")
    authoritative_total = (
        payload_total if payload_total is not None else (walk["cost"] if is_agy else 0)
    )
    payload_subagent = cost.get("subagent_usd")
    subagent_cost = (
        payload_subagent if payload_subagent is not None else walk["subagent_cost"]
    )
    return format_cost_with_subagents(authoritative_total, walk["cost"], subagent_cost)


def _line3(payload, walk, now, rate_limits, transcript_path, state_directory):
    # The Remote Control indicator (always, for Claude Code, and first
    # so it never moves), session wall/api timing, then the weekly-quota
    # exhaustion clock (only past 90% and projected to run out before reset),
    # then the live turn beacon + calibrated ETA (only while a turn is in
    # flight). The rest may be absent; join with the beacon's separator.
    session_id = payload.get("session_id") or payload.get("conversation_id") or ""
    cost = payload.get("cost") or {}
    is_agy = payload.get("product") == "antigravity"
    remote_control = (
        None if is_agy else format_remote_control(payload.get("remote_control"))
    )
    first_ts = walk.get("first_ts")
    timing_cost = (
        cost
        if cost.get("total_duration_ms") or not first_ts or now <= first_ts
        else {**cost, "total_duration_ms": int((now - first_ts) * 1000)}
    )
    return "  ·  ".join(
        part
        for part in (
            remote_control,
            format_session_timing(timing_cost),
            weekly_exhaustion(rate_limits),
            format_teammates(session_id, transcript_path, app_dir(), now),
            format_agy_subagents(payload.get("subagents")),
            _beacon_line(session_id),
            format_render_suffix(session_id, state_directory),
        )
        if part
    )


def render_claude_statusline(
    payload, cwd, walk, now, *, state_directory=None, session_count=None, agy_model=None
):
    """Render from the supplied walk; the resident server folds it incrementally."""
    workspace = payload.get("workspace") or {}
    # current_dir follows shell `cd`; project_dir is the fixed launch dir.
    cwd_display = _format_cwd(workspace.get("project_dir") or "", cwd)

    is_agy = payload.get("product") == "antigravity"
    if is_agy:
        model_id, display_name, effort = agy_model or resolve_agy_model(payload, walk)
    else:
        model_obj = payload.get("model") or {}
        model_id, display_name, effort = (
            model_obj.get("id") or "",
            model_obj.get("display_name") or "",
            model_obj.get("effort") or "",
        )
    context_used, window_size, current_usage = context_usage(payload, model_id)
    model_summary = format_model_badge(model_id, display_name, effort=effort)

    session_id = payload.get("session_id") or payload.get("conversation_id") or ""
    transcript_path = transcript_path_for(payload)

    cost = payload.get("cost") or {}
    cost_summary = _resolve_cost_summary(cost, walk, is_agy)
    # Session diffstat (+A/-B) straight from the payload; not money, so it shows
    # even under STATUSLINE_HIDE_COST.
    lines_summary = format_lines(
        cost.get("total_lines_added"), cost.get("total_lines_removed")
    )

    # Daily budget is flag-independent; compute once outside the compact loop.
    rate_limits = payload.get("rate_limits")
    agy_quota = payload.get("quota")
    effective_rate_limits = rate_limits or (
        agy_quota_to_rate_limits(agy_quota) if is_agy else None
    )
    sample_windows = (
        rate_limits
        if rate_limits is not None
        else (agy_quota_to_utilization_windows(agy_quota) if is_agy else None)
    )
    capture_utilization_samples(sample_windows, now)
    record_weekly_rate_limits(rate_limits, session_id, now)
    if rate_limits and session_id and isinstance(rate_limits.get("seven_day"), dict):
        effective_rate_limits = {
            **rate_limits,
            "seven_day": {**rate_limits["seven_day"], "source": str(session_id)},
        }
    day_budget_summary = format_day_budget(effective_rate_limits)

    # Antigravity CLI carries terminal width in the payload (no $COLUMNS env
    # var); Claude Code sets $COLUMNS directly, which always wins when present
    # (see compact.py). Threaded through both line 1's title fit-check and
    # line 2's compact-mode resolution.
    terminal_width_hint = payload.get("terminal_width")

    spinner = spinner_frame(now)
    turns_summary = format_turn_count(walk["user_prompts"], walk["assistant_turns"])
    line1 = _line1(
        payload,
        cwd,
        cwd_display,
        spinner,
        terminal_width_hint,
        turns_summary,
        state_directory,
        session_count=session_count,
    )

    # Resolve compact verbosity (STATUSLINE_COMPACT + $COLUMNS): re-render the
    # already-walked data at each flag set until it fits, then render once more.
    line2_inputs = Line2Inputs(
        model_summary,
        context_used,
        window_size,
        model_id,
        walk,
        rate_limits,
        day_budget_summary,
        cost_summary,
        hide_cost(),
        lines_summary,
        agy_quota=payload.get("quota"),
        current_usage=current_usage,
        is_agy=is_agy,
        pace_rate_limits=effective_rate_limits if rate_limits else None,
    )
    flags = resolve_flags(lambda f: render_line2(f, line2_inputs), terminal_width_hint)
    line2 = render_line2(flags, line2_inputs)

    line3 = _line3(
        payload, walk, now, effective_rate_limits, transcript_path, state_directory
    )

    return "\n".join(part for part in (line1, line2, line3) if part)

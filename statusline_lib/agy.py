"""Antigravity CLI ("agy") payload adapters.

Antigravity's stdin payload shares the Claude-common shape (`context_window`,
`model`, `workspace`, ...) while replacing `rate_limits` with its own `quota`
block (`gemini-5h`, `gemini-weekly`, `3p-5h`, `3p-weekly`) and adding live
session metadata (`agent_state`, `tool_confirmation_pending`, `cycle_mode`,
`sandbox`, `task_count`, `artifact_count`, `pending_input_count`, `subagents`).

Imports:
  base    -- color constants, color_high_bad
  costfmt -- format_cache (reused for the per-turn cache fallback)
  pace    -- _project_pace
"""

import os
from datetime import datetime

from .badge import _ORCHESTRATOR_VARIANTS
from .base import GREEN, ORANGE, RED, RESET, YELLOW, app_dir, color_high_bad
from .costfmt import format_cache
from .pace import _project_pace
from .settings_io import load_settings

_AGY_QUOTA_HORIZONS = {
    "5h": ("gemini-5h", "3p-5h"),
    "wk": ("gemini-weekly", "3p-weekly"),
}


def _model_spec_text(spec):
    if isinstance(spec, str):
        return spec.strip()
    if not isinstance(spec, dict):
        return ""
    base = str(spec.get("model") or spec.get("id") or "").strip()
    effort = str(spec.get("effort") or "").strip()
    return (
        f"{base} ({effort})"
        if base and effort and effort.lower() not in base.lower()
        else base
    )


def _agy_settings(settings_path):
    try:
        return load_settings(settings_path or os.path.join(app_dir(), "settings.json"))
    except (OSError, ValueError):
        return {}


def _orchestrator_selection(config, saved_model, previous, selected):
    config = config if isinstance(config, dict) else {}
    planner = _model_spec_text(config.get("planner"))
    executor = _model_spec_text(config.get("executor"))
    if selected and previous and previous.lower() != "none":
        if "orchestrator" in selected.lower():
            if not planner:
                return selected
        elif selected.lower() == saved_model.lower():
            return selected
        else:
            planner = selected
    elif not planner:
        planner = selected
    if planner and planner.lower() == executor.lower():
        return planner
    for variant in _ORCHESTRATOR_VARIANTS:
        if variant in planner.lower():
            return f"Orchestrator ({variant.capitalize()})"
    return ""


def resolve_agy_model(payload, walk=None, settings_path=None) -> tuple[str, str, str]:
    """Resolve Antigravity's active badge without relying on the last executing model."""
    model = payload.get("model") or {}
    raw_id = str(model.get("id") or "")
    display_name = str(model.get("display_name") or "")
    effort = str(model.get("effort") or "")
    walk = walk or {}
    selected = str(walk.get("selected_model") or "").strip()
    previous = str(walk.get("selected_model_from") or "").strip()
    if "orchestrator" in raw_id.lower() or "orchestrator" in display_name.lower():
        config = payload.get("orchestrator")
        saved_model = ""
        if not isinstance(config, dict):
            settings = _agy_settings(settings_path)
            saved_model = str(settings.get("model") or "")
            if not saved_model or "orchestrator" in saved_model.lower():
                config = settings.get("orchestrator")
        resolved = _orchestrator_selection(config, saved_model, previous, selected)
        if resolved:
            return resolved, resolved, ""
    elif selected and previous and previous.lower() != "none":
        return selected, selected, ""
    return raw_id, display_name, effort


def _agy_window_metrics(window):
    """(used_percentage, resets_at_unix) from one agy quota window dict, or
    (None, None) when the window is missing or malformed."""
    if not isinstance(window, dict):
        return None, None
    remaining = window.get("remaining_fraction")
    reset_time = window.get("reset_time")
    if remaining is None or not isinstance(reset_time, str):
        return None, None
    try:
        remaining = float(remaining)
        resets_at = datetime.fromisoformat(
            reset_time.replace("Z", "+00:00")
        ).timestamp()
    except (TypeError, ValueError):
        return None, None
    used_percentage = max(0.0, min(100.0, (1.0 - remaining) * 100.0))
    return used_percentage, resets_at


def _agy_most_constrained_keyed_window(quota, candidate_keys):
    """(key, used_percentage, resets_at_unix) for whichever of `candidate_keys`
    has the highest used_percentage, or None if none is usable."""
    best = None
    for key in candidate_keys:
        util, resets_at = _agy_window_metrics(quota.get(key))
        if util is not None and (best is None or util > best[1]):
            best = (key, util, resets_at)
    return best


def agy_quota_to_rate_limits(quota):
    """Convert Antigravity's `quota` block into Claude's `rate_limits` shape
    (`five_hour` / `seven_day`), picking the hottest window per horizon so
    `weekly_needle`, `weekly_sustainable_rate`, `weekly_exhaustion`, and
    `format_day_budget` work identically on Antigravity sessions."""
    if not isinstance(quota, dict) or not quota:
        return {}
    result = {}
    for horizon, rl_key in (("5h", "five_hour"), ("wk", "seven_day")):
        best = _agy_most_constrained_keyed_window(quota, _AGY_QUOTA_HORIZONS[horizon])
        if best is not None:
            key, util, resets_at = best
            result[rl_key] = {
                "used_percentage": util,
                "resets_at": resets_at,
                "pool": key.split("-", 1)[0],
            }
    return result


def agy_quota_to_utilization_windows(quota):
    """Convert every valid Antigravity `quota` window into the `{window_name:
    {used_percentage, resets_at}}` dict `utilization_log` records."""
    if not isinstance(quota, dict) or not quota:
        return {}
    windows = {}
    for key, raw_window in quota.items():
        if not isinstance(key, str):
            continue
        util, resets_at = _agy_window_metrics(raw_window)
        if util is not None:
            windows[key] = {"used_percentage": util, "resets_at": resets_at}
    return windows


# Muted grey -- matches the repo's secondary-label tone.
_MUTED_LABEL_COLOR = "\x1b[38;5;245m"
_AGENT_STATE_COLOR = _MUTED_LABEL_COLOR
_AGENT_STATE_GLYPHS = {
    "working": "●",
    "idle": "○",
}


def format_agy_quota(quota, show_pace=True):
    """Antigravity's answer to pace.format_quota: '5h: P% +Hh wk: P% +Hh',
    sourced from `quota` with per-horizon hottest-window selection and weekly
    warmup/trailing pace."""
    if not isinstance(quota, dict) or not quota:
        return ""
    parts = []
    for label, period_seconds, use_trailing in (
        ("5h", 5 * 3600, False),
        ("wk", 7 * 86400, True),
    ):
        best = _agy_most_constrained_keyed_window(quota, _AGY_QUOTA_HORIZONS[label])
        if best is None:
            continue
        key, util, resets_at = best
        pool = key.split("-", 1)[0]
        pct_part = color_high_bad(util, 75, 90)
        proj_part = (
            _project_pace(util, resets_at, period_seconds, use_trailing, pool=pool)
            if show_pace
            else ""
        )
        pool_suffix = f" {_MUTED_LABEL_COLOR}(3p){RESET}" if pool == "3p" else ""
        parts.append(f"{label}: {pct_part}{proj_part}{pool_suffix}")
    return " ".join(parts)


def format_agent_state(agent_state):
    """Small muted `[glyph state]` tag for Antigravity's `agent_state` field."""
    state = str(agent_state or "").strip()
    if not state:
        return ""
    glyph = _AGENT_STATE_GLYPHS.get(state.lower())
    label = f"{glyph} {state}" if glyph else state
    return f"{_AGENT_STATE_COLOR}[{label}]{RESET}"


def _positive_int(value):
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def format_agy_metadata_tags(payload):
    """Render Antigravity-only line-1 tags (`[! confirm]`, `[auto]`/`[plan]`,
    `[sandbox]`, and non-zero queued/task/artifact counts). Empty on Claude."""
    if not isinstance(payload, dict):
        return ""
    tags = []
    if payload.get("tool_confirmation_pending") is True:
        tags.append(f"{ORANGE}[! confirm]{RESET}")
    cycle_mode = str(payload.get("cycle_mode") or "").strip()
    if cycle_mode:
        tags.append(f"{_MUTED_LABEL_COLOR}[{cycle_mode}]{RESET}")
    sandbox = payload.get("sandbox")
    if isinstance(sandbox, dict) and sandbox.get("enabled") is True:
        tags.append(f"{_MUTED_LABEL_COLOR}[sandbox]{RESET}")
    queued = _positive_int(payload.get("pending_input_count"))
    if queued:
        tags.append(f"{YELLOW}[{queued} queued]{RESET}")
    tasks = _positive_int(payload.get("task_count"))
    if tasks:
        noun = "task" if tasks == 1 else "tasks"
        tags.append(f"{_MUTED_LABEL_COLOR}[{tasks} {noun}]{RESET}")
    artifacts = _positive_int(payload.get("artifact_count"))
    if artifacts:
        noun = "artifact" if artifacts == 1 else "artifacts"
        tags.append(f"{_MUTED_LABEL_COLOR}[{artifacts} {noun}]{RESET}")
    return " ".join(tags)


_SUBAGENT_ACTIVE_STATES = ("running", "working", "in_progress", "active")
_SUBAGENT_FAILED_STATES = ("failed", "error", "killed", "cancelled", "canceled")
_SUBAGENT_DONE_STATES = ("done", "completed", "complete", "succeeded")


def format_agy_subagents(subagents):
    """Line-3 summary of Antigravity's `subagents` list (`[{name, role, status}]`),
    since Antigravity CLI has no `subagentStatusLine` panel."""
    if not isinstance(subagents, list) or not subagents:
        return ""
    rendered_entries = []
    for item in subagents:
        if not isinstance(item, dict):
            continue
        label = str(item.get("role") or item.get("name") or "").strip()
        if not label:
            continue
        status = str(item.get("status") or "").strip()
        status_lower = status.lower()
        if status_lower in _SUBAGENT_ACTIVE_STATES:
            glyph = f"{GREEN}●{RESET}"
        elif status_lower in _SUBAGENT_FAILED_STATES:
            glyph = f"{RED}✗{RESET}"
        elif status_lower in _SUBAGENT_DONE_STATES:
            glyph = f"{_MUTED_LABEL_COLOR}✓{RESET}"
        else:
            glyph = f"{_MUTED_LABEL_COLOR}○{RESET}"
        suffix = f" ({status})" if status else ""
        rendered_entries.append(f"{glyph} {_MUTED_LABEL_COLOR}{label}{suffix}{RESET}")
    if not rendered_entries:
        return ""
    return f"{_MUTED_LABEL_COLOR}agents:{RESET} " + ", ".join(rendered_entries)


_TURN_LABEL = "turn"


def format_agy_cache(current_usage, show_hit=True):
    """Reduced per-turn cache fallback from `context_window.current_usage` when
    no transcript walk cache data is available."""
    if not isinstance(current_usage, dict):
        return ""
    read = int(current_usage.get("cache_read_input_tokens") or 0)
    write = int(current_usage.get("cache_creation_input_tokens") or 0)
    if read <= 0 and write <= 0:
        return ""
    input_t = int(current_usage.get("input_tokens") or 0)
    body = format_cache(read, write, input_t, show_costs=False, show_hit=show_hit)
    return f"{_MUTED_LABEL_COLOR}{_TURN_LABEL}{RESET} {body}"

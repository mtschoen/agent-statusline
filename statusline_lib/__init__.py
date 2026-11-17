"""Shared rendering helpers for the agent-statusline statuslines.

Used by:
  statusline.py            -- main session: up to 3-line layout
  subagent_statusline.py   -- per-agent panel rows: 1-line metrics

Cost handling differs between the two callers:
  Main script shows the authoritative `cost.total_cost_usd` from the stdin
  payload for the PARENT session, then adds our own estimate of subagent spend.
  The payload is parent-only -- subagents run as isolated sessions invisible to
  it (Claude Code issue #48040) -- so the authoritative figure alone undercounts
  subagent-heavy sessions. Subagent script derives cost from the agent JSONL
  since the per-task fields don't include cost. The walker computes parent and
  subagent costs in one pass so neither path needs a second iteration.

Per-Mtok rates, the TTL-split cache-write multipliers (1.25x for 5-minute
writes, 2.0x for 1-hour writes - see _write_cost), and the $0.01/web-search
charge match the canonical constants in ~/.claude/CLAUDE.md ("Cost-estimation
formula") and were verified against ~/.claude.json's authoritative per-model
costUSD: our formula matches the harness to the penny across the fleet (every
deviating project reconciles exactly once 1-hour writes bill at 2.0x). Rates
were re-verified 2026-11-16 against https://platform.claude.com/docs/en/about-claude/pricing
(per-version rows: Fable/Mythos 5.2 $8/$40 and 5.1 $10/$50 with 0.025x cache
reads, Opus 5.5 $4/$20 with 0.05x cache reads, Sonnet 5.5 $2/$10 with 0.05x
cache reads, Sonnet 5 $2/$10 with 0.1x cache reads, and Haiku 5.5 $0.10/$0.50
up to 100,000 prompt tokens per request and $0.50/$2.50 above 100,000 with
0.1x cache reads). The Opus 1M-context tier doubling is NOT modeled
because the harness does not apply it (official "Long context pricing": the
full 1M window bills at standard rates).

Package layout (dependency order, no cycles):
  base     -- _json_loads (orjson fallback), color constants, fmt, color helpers,
              state_dir/sanitize_state_key, entry-script glue (hostname,
              is_local_mode, spinner_frame, safe_write, log_traceback)
  ttlcache -- generic single-value TTL disk-cache mechanics (read/write,
              plus read_raw_cache for stale-while-revalidate callers),
              shared by the git-ref and beacons-latest caches
  server_jobs  -- in-process refresh jobs (request_refresh / WorkerPool)
                  shared by every cache that serves stale while revalidating
  gitref   -- stale-while-revalidate cache around the two git subprocess
              calls behind _git_ref (branch + short hash)
  beacon_cache -- stale-while-revalidate cache around the beacons-latest
              walker call
  rendertimer  -- previous-render duration + session-peak state (ui Xms suffix)
  settings_io / claude_family_install -- install.py's settings-JSON merge
              helpers (pure dict-in/dict-out; not re-exported here)
  cachefmt -- shared cache count/hit formatting across harness adapters
  prefs    -- live ~/.claude/.statusline-prefs.json resolver (pref/pref_bool)
  sessions -- pure cached session-count reads on the render path; psutil walks
              run only in pool-scheduled refreshes
  walker   -- binary discovery, root resolution, native pace bridge
  cost     -- cost calc, transcript walking, context/cache/model-badge formatting
  beacon   -- beacon scanning, format_beacon, format_calibrated_eta, session timing
  diffstat -- format_lines (session +/- line counts for line 2)
  pace_walk -- transcript discovery/parsing and hourly spend aggregation
  pace      -- pace cache, quota projections, and quota formatting
  teams    -- agent-teams teammate summary line (subagentStatusLine can't reach it)
  turns    -- line-1 session turn counter (typed prompts, assistant-step fallback)
  agy      -- Antigravity CLI payload adapters: quota -> 5h/wk render, agent_state
              tag, per-turn cache fallback (payload-only, no transcript walk)
"""

# ruff: noqa: F401
# All imports below are intentional public/private re-exports that make the
# package API one flat namespace.  Many underscore names are
# imported by external code (verify scripts, install.py) via
# `statusline_lib._name`, so they MUST appear as package attributes even
# though nothing inside this file calls them.

from .agy import (
    _AGENT_STATE_GLYPHS,
    _AGY_QUOTA_HORIZONS,
    _agy_most_constrained_window,
    _agy_window_metrics,
    format_agent_state,
    format_agy_cache,
    format_agy_quota,
)
from .badge import (
    _GEMINI_VARIANT_COLORS,
    _MODEL_BADGES,
    COMPACT_BUFFER_TOKENS,
    ORANGE_THRESHOLD_1M_TOKENS,
    RED_MARGIN_TOKENS,
    _format_gemini_badge,
    _gemini_tier_for,
    _gemini_variant_for,
    _gemini_version_for,
    _qwen_size_for,
    _qwen_version_for,
    _version_for,
    ctx_window_for_model,
    format_context,
    format_model_badge,
)
from .base import (
    CACHE_READ,
    CACHE_WRITE,
    CTX_DENOM,
    GREEN,
    ORANGE,
    RAMP,
    RED,
    RESET,
    SPINNER_FRAMES,
    YELLOW,
    _json_loads,
    app_dir,
    color_high_bad,
    color_high_good,
    fmt,
    hostname,
    is_local_mode,
    log_traceback,
    platform_name,
    ramp_color,
    ramp_color_for,
    safe_write,
    sanitize_state_key,
    spinner_frame,
    state_dir,
)
from .beacon import (
    _BEACON_DRIFT_COLOR,
    _BEACON_STALE_SECONDS,
    _BIAS_CACHE_PATH,
    _BIAS_CACHE_TTL_SECONDS,
    _CALIBRATION_MIN_PAIRS,
    _DRIFT_MATERIAL_ELAPSED_SECONDS,
    _DRIFT_MATERIAL_RATIO,
    _DRIFT_MODERATE_RATIO,
    _SESSION_TIMING_COLOR,
    _bias_factor_cached,
    _compute_objective_drift,
    _find_beacon_anchors,
    _find_session_jsonl,
    _fmt_duration_ms,
    _format_clock_and_elapsed,
    format_beacon,
    format_calibrated_eta,
    format_session_timing,
)
from .beacon_anchors import (
    _BEACON_BLOCK_RE,
    _apply_beacon,
    _iter_assistant_beacons,
    _iter_beacons_in_text,
    _scan_beacon_anchors,
)
from .burnrate import (
    RATE_COLOR,
    _daily_budget,
    _five_min_rate,
    _has_quota,
    _local_midnight_unix,
    _sum_window_spend,
    _window_spend_cached,
    format_burn_rate,
    format_day_budget,
)
from .cachefmt import (
    cache_hit_percent,
    format_cache_hit,
    format_cache_read,
    format_cache_write,
)
from .compact import (
    DROP_ORDER,
    full_flags,
    resolve_flags,
    terminal_columns,
    visible_width,
)
from .cost import (
    _RATES,
    _WEB_SEARCH_COST_USD,
    TTL_MIN_WRITE_TOKENS,
    _accumulate_assistant_turn,
    _cost_for_turn,
    _rates_for,
    _walk_one_transcript,
    walk_transcript,
)
from .costfmt import (
    _COST_DRIFT_MAJOR_THRESHOLD,
    _COST_DRIFT_OVER_COLOR,
    _COST_DRIFT_OVER_MAJOR_COLOR,
    _COST_DRIFT_THRESHOLD,
    _COST_DRIFT_UNDER_COLOR,
    _COST_DRIFT_UNDER_MAJOR_COLOR,
    _SUBAGENT_COST_COLOR,
    _SUM_COST_THRESHOLD_RED,
    _SUM_COST_THRESHOLD_YELLOW,
    TTL_WARN_GLYPH,
    _cost_threshold_color,
    _sum_threshold_color,
    format_cache,
    format_cost,
    format_cost_with_subagents,
    format_ttl,
)
from .diffstat import (
    format_lines,
)
from .fable_quota import (
    format_fable_quota,
)
from .pace import (
    _PACE_CACHE_TTL_SECONDS,
    _PACE_HOURLY_CACHE_PATH,
    ARROW_DOWN,
    ARROW_UP,
    ON_TARGET_GLYPH,
    _fmt_delta_hours,
    _now_unix,
    _pace_hourly_cached,
    _project_pace,
    _walk_pace_hourly,
    _weekly_deltas,
    format_quota,
    weekly_exhaustion,
    weekly_needle,
)
from .pace_walk import (
    _discover_pace_groups,
    _pace_hourly_for_file,
    _parse_pace_line,
    _sum_hourly,
    _walk_hourly_inline,
    _walk_hourly_parallel,
    _walk_session_hourly,
)
from .prefs import (
    load_prefs,
    pref,
    pref_bool,
    prefs_path,
)
from .qwen import (
    _model_summaries,
    _safe_int,
    _safe_str,
    format_qwen_api_stats,
    format_qwen_cache,
    format_qwen_files,
    format_qwen_thinking,
    format_qwen_tokens,
    render_qwen_statusline,
)
from .render_subagent import (
    _DEFAULT_ICON,
    _ERROR_LOG,
    _LEAD_TYPES,
    _MAIN_INPUT_LOG,
    _STATUS_ICON,
    _TERMINAL,
    _agent_jsonl_path,
    _format_elapsed,
    _is_lead_task,
    _is_terminal,
    _live_payload_for_session,
    _log_error,
    _metrics_for_task,
    _row_for_task,
    _status_icon,
    render_subagent_rows,
)
from .sessions import (
    _SESSION_DEBOUNCE_DWELL_SECONDS,
    _count_via_psutil,
    _is_child_session_env,
    _load_debounce_state,
    _load_session_count_cache,
    _process_matches,
    _resolve_psutil,
    _save_debounce_state,
    _save_session_count_cache,
    count_active_sessions,
    debounce_session_count,
    load_session_count_entry,
    session_count_cache_path,
)
from .teams import (
    IDLE_THRESHOLD_SECONDS,
    _is_active,
    _load_team_config,
    _team_name_for_session,
    _teammate_jsonl,
    _teammate_summary,
    format_teammates,
)
from .ttlcache import (
    read_ttl_cache,
    write_ttl_cache,
)
from .turns import (
    format_turn_count,
)
from .walker import (
    _WALKER_BIN_ENV,
    _WALKER_ROOTS_CONFIG_PATH,
    _find_walker_binary,
    _walker_root_list,
    _walker_subcommand,
)

__all__ = [
    "CACHE_READ",
    "CACHE_WRITE",
    "COMPACT_BUFFER_TOKENS",
    "CTX_DENOM",
    "DROP_ORDER",
    "GREEN",
    "IDLE_THRESHOLD_SECONDS",
    "ORANGE",
    "RAMP",
    "RED",
    "RED_MARGIN_TOKENS",
    "RESET",
    "SPINNER_FRAMES",
    "YELLOW",
    "app_dir",
    "cache_hit_percent",
    "color_high_bad",
    "color_high_good",
    "count_active_sessions",
    "ctx_window_for_model",
    "debounce_session_count",
    "fmt",
    "format_agent_state",
    "format_agy_cache",
    "format_agy_quota",
    "format_beacon",
    "format_burn_rate",
    "format_cache",
    "format_cache_hit",
    "format_cache_read",
    "format_cache_write",
    "format_calibrated_eta",
    "format_context",
    "format_cost",
    "format_cost_with_subagents",
    "format_day_budget",
    "format_fable_quota",
    "format_lines",
    "format_model_badge",
    "format_quota",
    "format_qwen_api_stats",
    "format_qwen_cache",
    "format_qwen_files",
    "format_qwen_thinking",
    "format_qwen_tokens",
    "format_session_timing",
    "format_teammates",
    "format_ttl",
    "format_turn_count",
    "full_flags",
    "hostname",
    "is_local_mode",
    "load_prefs",
    "load_session_count_entry",
    "log_traceback",
    "platform_name",
    "pref",
    "pref_bool",
    "prefs_path",
    "ramp_color",
    "ramp_color_for",
    "read_ttl_cache",
    "render_qwen_statusline",
    "render_subagent_rows",
    "resolve_flags",
    "safe_write",
    "sanitize_state_key",
    "session_count_cache_path",
    "spinner_frame",
    "state_dir",
    "terminal_columns",
    "visible_width",
    "walk_transcript",
    "weekly_exhaustion",
    "weekly_needle",
    "write_ttl_cache",
]

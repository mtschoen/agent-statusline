"""Cost calculation and transcript walking.

The cost/cache *rendering* helpers (format_cache, format_ttl, format_cost,
format_cost_with_subagents and their color/threshold constants) live in the
sibling costfmt.py; this file keeps the transcript walk + per-turn
accumulation. They were once one module - the split keeps each under the aislop
400-line file gate. The package __init__ aggregates the public API from both, so
callers use `statusline_lib.format_cache` / `statusline_lib.walk_transcript`
regardless of which module defines them.

The accumulator seam (new_walk_accumulator, fold_transcript_lines,
summarize_walk, _walk_one_transcript) lives in the sibling cost_walk.py for
the same line-budget reason; this module re-exports them so
`from statusline_lib.cost import new_walk_accumulator` keeps working.
walk_transcript, below, composes the three public steps.

Imports:
  cost_walk -- new_walk_accumulator, fold_transcript_lines, summarize_walk,
               _walk_one_transcript (the accumulator seam)
"""

import glob
import os
import re
from datetime import datetime

from .agy_transcript import is_agy_user_prompt, normalize_agy_assistant_entry
from .cost_walk import _walk_one_transcript, new_walk_accumulator, summarize_walk
from .cost_walk import fold_transcript_lines as fold_transcript_lines

# Per-MTok rates, verified 2026-11-16 against
# https://platform.claude.com/docs/en/about-claude/pricing. Family defaults;
# _VERSION_PRICES overrides them for versions whose published price differs.
_RATES = {
    "fable": (10.0, 50.0),
    "opus": (5.0, 25.0),
    "sonnet": (3.0, 15.0),
    "haiku": (1.0, 5.0),
}

# Cache hits bill at 0.1x base input except on Fable 5.1/5.2 and Mythos 5.1/5.2
# (0.025x) and Opus 5.5/5.6 and Sonnet 5.5/5.6 (0.05x).
CACHE_READ_MULT = 0.1

_HAIKU_5_5_RE = re.compile(r"haiku-5[-.]5")
_HAIKU_5_5_TIER_TOKENS = 100_000
_HAIKU_5_5_HIGH_ROW = (0.50, 2.50, CACHE_READ_MULT)

# (pattern, input_per_mtok, output_per_mtok, cache_read_multiplier), first match
# wins. "sonnet-5" does NOT match "claude-sonnet-4-5". Sonnet 5, 5.5 and 5.6 bill
# $2/$10 ($0.10/MTok 0.05x cache reads on 5.5/5.6, $0.20/MTok 0.1x on 5): the
# introductory price became the standard one and the planned 2026-09-01 step to
# $3/$15 never happened. Haiku 5.5 bills $0.10/$0.50 up to 100,000 prompt tokens
# per request and $0.50/$2.50 above 100,000 (both with 0.1x cache reads).
_VERSION_PRICES = (
    (re.compile(r"(fable|mythos)-5[-.]2"), 8.0, 40.0, 0.025),
    (re.compile(r"(fable|mythos)-5[-.]1"), 10.0, 50.0, 0.025),
    (re.compile(r"opus-5[-.][56]"), 4.0, 20.0, 0.05),
    (
        re.compile(
            r"opus-4(?:[-.]1)?(?:[-@]\d{8})?(?:-v\d+(?::\d+)?)?"
            r"(?:-(?:thinking|low|medium|high))?(?:\[|$)",
            re.ASCII,
        ),
        15.0,
        75.0,
        CACHE_READ_MULT,
    ),
    (re.compile(r"sonnet-5[-.][56]"), 2.0, 10.0, 0.05),
    (re.compile(r"sonnet-5(?:-|\[|$)"), 2.0, 10.0, CACHE_READ_MULT),
    (_HAIKU_5_5_RE, 0.10, 0.50, CACHE_READ_MULT),
    (re.compile(r"haiku-3-5|3-5-haiku"), 0.8, 4.0, CACHE_READ_MULT),
    (re.compile(r"carbon"), 8.0, 40.0, CACHE_READ_MULT),
    (
        re.compile(r"neon|orchestrator|gemini[\s-]*(?:\d+(?:\.\d+)?[\s-]*)?pro"),
        3.0,
        15.0,
        CACHE_READ_MULT,
    ),
    (re.compile(r"argon"), 2.0, 10.0, CACHE_READ_MULT),
    (re.compile(r"hydrogen|flash"), 0.50, 2.50, CACHE_READ_MULT),
)

_WEB_SEARCH_COST_USD = 0.01

# Cache-write cost depends on the write's TTL: a 5-minute write bills at 1.25x
# base input, a 1-hour write at 2.0x (platform.claude.com/docs/en/about-claude/
# pricing -> the "5m Cache Writes" / "1h Cache Writes" columns). The split lives
# in usage.cache_creation.ephemeral_{5m,1h}_input_tokens. Claude Code subscription
# sessions write 1h cache, so a flat 1.25x under-bills them by the 0.75x delta -
# the dominant source of drift from the harness's authoritative total_cost_usd.
WRITE_MULT_5M = 1.25
WRITE_MULT_1H = 2.0

# A non-first parent turn writing at least this much cache after an idle gap
# that outlived the prior turn's written TTL counts as a rewrite (see the
# eviction gate in _accumulate_assistant_turn; deliberately no read-based
# condition). The floor suppresses degenerate tiny-write turns from counting.
# Tunable.
TTL_MIN_WRITE_TOKENS = 1000

# ...but a rewrite only counts as a *TTL* eviction when the idle gap since the
# previous turn exceeds the lifetime the prior turn's cache was written with. A
# rewrite seconds after the prior turn is a tool-array/compaction/resume bust
# (e.g. ToolSearch loading a deferred tool reorders the tool block and busts the
# prefix), not an idle timeout - so it must NOT be blamed on TTL. The lifetime is
# not fixed: subscription auth writes 1h cache, API-key/Bedrock/Vertex default to
# 5m, so the gate derives the threshold per-turn from the usage breakdown rather
# than assuming one value. With no timestamps the gap is unknowable and nothing
# counts (conservative).
TTL_5M_SECONDS = 300
TTL_1H_SECONDS = 3600


def _parse_ts(value):
    """Parse a transcript ISO-8601 timestamp to epoch seconds, or None."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _written_ttl_seconds(usage):
    """Lifetime (s) of the cache this turn wrote, from the ephemeral breakdown.

    `cache_creation.ephemeral_{5m,1h}_input_tokens` tells us which TTL the write
    used. Falls back to the longer 1h lifetime when the breakdown is absent so an
    unknown write is treated conservatively (a longer gap is required to blame an
    eviction on TTL).
    """
    creation = usage.get("cache_creation") or {}
    hour = int(creation.get("ephemeral_1h_input_tokens") or 0)
    five_min = int(creation.get("ephemeral_5m_input_tokens") or 0)
    if hour or five_min:
        return TTL_1H_SECONDS if hour >= five_min else TTL_5M_SECONDS
    return TTL_1H_SECONDS


def _prompt_tokens(usage):
    """Prompt token count for request-tier pricing (input + cache read + write).

    Output tokens do not count toward prompt length. When the flat
    `cache_creation_input_tokens` total is absent, falls back to the sum of the
    `ephemeral_{5m,1h}_input_tokens` breakdown.
    """
    if not usage:
        return 0
    creation = usage.get("cache_creation") or {}
    write = int(usage.get("cache_creation_input_tokens") or 0) or (
        int(creation.get("ephemeral_5m_input_tokens") or 0)
        + int(creation.get("ephemeral_1h_input_tokens") or 0)
    )
    return (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
        + write
    )


def _price_row(model_id, usage=None):
    """(input_per_mtok, output_per_mtok, cache_read_multiplier) for a model id.

    A matching _VERSION_PRICES row wins; otherwise the ordered family substring
    match applies (first hit wins, mirroring agent-walker SPEC.md):
    fable/mythos -> opus -> haiku -> generic sonnet. Haiku 5.5 switches to its
    >100k-prompt tier when `usage`'s prompt tokens exceed _HAIKU_5_5_TIER_TOKENS.
    """
    mid = (model_id or "").lower()
    if _HAIKU_5_5_RE.search(mid) and _prompt_tokens(usage) > _HAIKU_5_5_TIER_TOKENS:
        return _HAIKU_5_5_HIGH_ROW
    for pattern, inp_rate, out_rate, read_mult in _VERSION_PRICES:
        if pattern.search(mid):
            return inp_rate, out_rate, read_mult
    if "fable" in mid or "mythos" in mid:
        family = "fable"
    elif "opus" in mid:
        family = "opus"
    elif "haiku" in mid:
        family = "haiku"
    else:
        # sonnet -- and any unknown family -- falls back to sonnet rates rather
        # than zero so an unrecognized model doesn't silently render as free.
        family = "sonnet"
    inp_rate, out_rate = _RATES[family]
    return inp_rate, out_rate, CACHE_READ_MULT


def _rates_for(model_id):
    """(input_per_mtok, output_per_mtok) for a model id."""
    inp_rate, out_rate, _read_mult = _price_row(model_id)
    return inp_rate, out_rate


def _write_cost(usage, inp_rate):
    """Dollar cost of this turn's cache writes, split by TTL.

    5-minute writes bill at WRITE_MULT_5M x base input, 1-hour writes at
    WRITE_MULT_1H x. The ephemeral_{5m,1h} breakdown in usage.cache_creation says
    which. When that breakdown is absent (older or API-key/Bedrock transcripts
    that only carry the flat cache_creation_input_tokens), fall back to the 5m
    multiplier - the single value used before the TTL split existed.
    """
    creation = usage.get("cache_creation") or {}
    five = int(creation.get("ephemeral_5m_input_tokens") or 0)
    hour = int(creation.get("ephemeral_1h_input_tokens") or 0)
    if five or hour:
        return (five * WRITE_MULT_5M + hour * WRITE_MULT_1H) * inp_rate / 1_000_000.0
    flat = int(usage.get("cache_creation_input_tokens") or 0)
    return flat * WRITE_MULT_5M * inp_rate / 1_000_000.0


def _cost_for_turn(usage, model_id):
    """Per-Mtok token cost for one assistant turn, plus per-request web search.

    Web search is billed per request, not per token; $0.01 each was verified
    against ~/.claude.json's authoritative per-model costUSD. Cache writes are
    billed by TTL via _write_cost (5m at 1.25x, 1h at 2.0x).
    """
    inp_rate, out_rate, read_mult = _price_row(model_id, usage)
    i = int(usage.get("input_tokens") or 0)
    r = int(usage.get("cache_read_input_tokens") or 0)
    o = int(usage.get("output_tokens") or 0)
    web_searches = int(
        (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    )
    token_cost = (
        i * inp_rate + r * (inp_rate * read_mult) + o * out_rate
    ) / 1_000_000.0 + _write_cost(usage, inp_rate)
    return token_cost + web_searches * _WEB_SEARCH_COST_USD


def _accumulate_assistant_turn(entry, acc, seen_ids):
    """Fold one transcript line into the running totals `acc`. No-op for
    non-assistant turns and for duplicate message ids."""
    if entry.get("type") == "PLANNER_RESPONSE":
        entry = normalize_agy_assistant_entry(entry)
    msg = entry.get("message") or {}
    if msg.get("role") != "assistant":
        return
    mid = msg.get("id")
    if mid:
        # transcripts repeat assistant turns under one message.id (snapshots/
        # checkpoints carry the same usage); count once.
        if mid in seen_ids:
            return
        seen_ids.add(mid)
    acc["assistant_turns"] += 1
    u = msg.get("usage") or {}
    r = int(u.get("cache_read_input_tokens") or 0)
    w = int(u.get("cache_creation_input_tokens") or 0)
    i = int(u.get("input_tokens") or 0)
    o = int(u.get("output_tokens") or 0)
    acc["read"] += r
    acc["write"] += w
    acc["input"] += i
    acc["output"] += o
    model_id = msg.get("model") or ""
    if model_id:
        acc["last_model"] = model_id
    rate_model = model_id or acc["last_model"]
    turn_cost = _cost_for_turn(u, rate_model)
    acc["cost"] += turn_cost
    if acc.get("track_user_prompts") and turn_cost > 0:
        acc["current_turn_cost"] += turn_cost
        acc["last_turn_cost"] = acc["current_turn_cost"]
        acc["last_step_cost"] = turn_cost
    inp_rate, out_rate, read_mult = _price_row(rate_model, u)
    acc["read_cost"] += r * inp_rate * read_mult / 1_000_000.0
    acc["write_cost"] += _write_cost(u, inp_rate)
    # The other two cost dimensions, so the full breakdown reconciles to total:
    # fresh (uncached) input at the plain input rate, output at the output rate.
    acc["input_cost"] += i * inp_rate / 1_000_000.0
    acc["output_cost"] += o * out_rate / 1_000_000.0
    # TTL eviction: parent-only non-first turn with a substantial rewrite
    # (w >= TTL_MIN_WRITE_TOKENS) AND an idle gap since the prior turn exceeding
    # the TTL the prior turn's cache was written with. Deliberately carries no
    # read-based condition: shared system-prompt prefixes mask r==0 across
    # sibling sessions, and fixed prefix reads distort read:write ratios on
    # small sessions. The write floor keeps trivial writes from tripping the gate.
    cur_ts = _parse_ts(entry.get("timestamp"))
    prev_ts = acc.get("last_turn_ts")
    prev_ttl = acc.get("last_turn_ttl_seconds") or TTL_1H_SECONDS
    idle_gap_exceeded = (
        prev_ts is not None and cur_ts is not None and (cur_ts - prev_ts) > prev_ttl
    )
    if (
        acc.get("track_evictions")
        and acc["assistant_turns"] > 1
        and w >= TTL_MIN_WRITE_TOKENS
        and idle_gap_exceeded
    ):
        acc["ttl_evictions"] += 1
        # Waste = what the rewrite actually billed (5m at 1.25x, 1h at 2.0x, via
        # _write_cost) minus what reading those w tokens warm would have cost.
        acc["ttl_wasted"] += _write_cost(u, inp_rate) - (
            w * inp_rate * read_mult / 1_000_000.0
        )
    acc["last_turn_ts"] = cur_ts
    acc["last_turn_ttl_seconds"] = _written_ttl_seconds(u)
    acc["last_input"] = i
    acc["last_cache_create"] = w
    acc["last_cache_read"] = r


def _typed_prompt_text(content):
    """Extract the user-typed text from a `message.content` value.

    Plain strings are the common shape, but Claude Code also emits genuine
    user prompts as content-block lists (`[{"type": "text", "text": ...}]`),
    so a list is not synonymous with a tool result. Tool results arrive as
    lists of `tool_result` blocks and carry no typed text; only non-empty
    `text` blocks count. Returns "" when there is no user-typed text.
    """
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [
        text
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance((text := block.get("text")), str)
    ]
    return " ".join(part.strip() for part in parts if part.strip())


def _accumulate_user_prompt(entry, acc):
    """Count one typed user prompt per qualifying transcript line.

    Parent-transcript only (`track_user_prompts`, mirroring the eviction
    gate): a subagent transcript's user message is its task prompt, not a
    user turn of this session. Tool results arrive as `user` entries whose
    content is an all-`tool_result` block list, harness bookkeeping lines are
    flagged `isMeta`/`isSidechain`, and local slash-command output is a
    `<local-command-...>` wrapper; none of those are typed prompts.
    """
    if not acc.get("track_user_prompts"):
        return
    if is_agy_user_prompt(entry):
        acc["user_prompts"] += 1
        acc["current_turn_cost"] = 0.0
        return
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return
    content = (entry.get("message") or {}).get("content")
    text = _typed_prompt_text(content)
    if not text or text.startswith("<local-command"):
        return
    acc["user_prompts"] += 1
    acc["current_turn_cost"] = 0.0


def walk_transcript(path, include_subagents=False):
    """Sum cache/input/output tokens, compute cost, snapshot most-recent turn.

    Returns:
      cache_read, cache_write, input_total, output_total -- session sums
      read_cost, write_cost, input_cost, output_cost     -- the four $ components
                                                            (sum = token cost; lets
                                                            the full breakdown reconcile)
      cost                                               -- $, derived (parent + subagents)
      parent_cost, subagent_cost                         -- $ split (subagent_cost 0 unless include_subagents)
      last_model_id                                      -- model on most recent assistant turn
      selected_model, selected_model_from                -- latest Antigravity model switch
      last_input, last_cache_create, last_cache_read     -- usage of most recent turn
                                                            (used to derive ctx_used at "now")
      user_prompts                                       -- typed-prompt count, parent only
      assistant_turns                                    -- deduped assistant-turn count
                                                            (parent + subagents when included)

    `include_subagents=True` (main script) also walks
    <path-without-.jsonl>/subagents/agent-*.jsonl so the cache total reflects
    everything attributed to this session. The subagent script passes False.
    """
    acc = new_walk_accumulator()
    seen_ids = set()

    parent_cost = 0.0
    if path and os.path.exists(path):
        # Eviction tracking is parent-only: a subagent's first turn is a full
        # write by construction and isn't user-controllable cache behavior.
        # User-prompt counting is parent-only too: a subagent transcript's
        # user message is its task prompt, not a turn the user typed.
        acc["track_evictions"] = True
        acc["track_user_prompts"] = True
        _walk_one_transcript(path, acc, seen_ids)
        parent_cost = acc["cost"]
        if include_subagents and path.endswith(".jsonl"):
            acc["track_evictions"] = False
            acc["track_user_prompts"] = False
            sub_dir = path[:-6] + "/subagents"
            if os.path.isdir(sub_dir):
                for sub in glob.glob(os.path.join(sub_dir, "agent-*.jsonl")):
                    _walk_one_transcript(sub, acc, seen_ids)

    return summarize_walk(acc, parent_cost)

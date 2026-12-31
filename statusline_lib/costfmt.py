"""Cost/cache segment rendering for line 2.

Split out of cost.py (which keeps the transcript-walking + accumulation) to
stay under the aislop 400-line file gate. cost.py re-exports every public name
here, so `statusline_lib.cost.format_cache` (and the rest) still resolve - this
module is the implementation home, cost.py the back-compat surface.

Imports: base only (color constants, fmt, color_high_good) -- a leaf module, no
dependency back on cost.py's walk.
"""

from .base import (
    CACHE_READ,
    CACHE_WRITE,
    GREEN,
    INPUT_TOK,
    ORANGE,
    OUTPUT_TOK,
    RED,
    RESET,
    YELLOW,
    fmt,
)
from .cachefmt import format_cache_hit, format_cache_read, format_cache_write

# U+FE0E text-presentation selector keeps the warning glyph monochrome so the
# ANSI red wins cross-platform (Windows Terminal would otherwise color-font it),
# matching the on-target yin-yang's treatment.
TTL_WARN_GLYPH = "⚠︎"


def format_cache(
    read,
    write,
    input_t,
    read_cost=None,
    write_cost=None,
    show_costs=True,
    show_hit=True,
    output_t=0,
    input_cost=None,
    output_cost=None,
    show_input=False,
    show_output=False,
):
    """`[input (cost) /] reads (cost) / writes (cost) [/ output (cost)] / hit %`.

    The cache pair (read/write tokens + hit%) is the essential core and never
    sheds its token counts. Around it sit the two optional full-breakdown
    figures - fresh `input` (steel blue) and `output` (violet) - each rendered
    `tokens (cost)` so all four $ components are visible and sum to the token
    cost. They are off by default and gated on their own cost arg, so any caller
    that omits them (subagent render, compact mode) is byte-identical to before.
    The full-breakdown figures drop FIRST under width pressure (see
    compact.DROP_ORDER), leaving read/write/hit% as the last cache fields to go.

    The read/write per-figure $ parens render only when both cost args are
    supplied AND `show_costs`; the $ reuses each figure's identity color (teal
    read, orange write). `show_hit=False` drops the trailing hit%.
    """
    total_in = read + write + input_t
    if total_in <= 0:
        return ""
    with_costs = show_costs and read_cost is not None and write_cost is not None
    read_part = format_cache_read(read)
    write_part = format_cache_write(write)
    if with_costs:
        read_part += f" {CACHE_READ}(${read_cost:.2f}){RESET}"
        write_part += f" {CACHE_WRITE}(${write_cost:.2f}){RESET}"
    parts = []
    if show_input and input_cost is not None:
        parts.append(f"{INPUT_TOK}{fmt(input_t)} (${input_cost:.2f}){RESET}")
    parts.append(read_part)
    parts.append(write_part)
    if show_output and output_cost is not None:
        parts.append(f"{OUTPUT_TOK}{fmt(output_t)} (${output_cost:.2f}){RESET}")
    segment = " / ".join(parts)
    if show_hit:
        segment += f" / {format_cache_hit(read, total_in, ' hit')}"
    return segment


def format_ttl(evictions, wasted, show_wasted=True):
    """Loud red cache-eviction counter, or "" when there were no evictions.

    `⚠ TTL:N` plus ` (~$X.XX)` of estimated wasted spend when `show_wasted`.
    Whole segment is red - it is a problem signal, not a routine metric.
    """
    if not evictions or evictions <= 0:
        return ""
    segment = f"{RED}{TTL_WARN_GLYPH} TTL:{evictions}{RESET}"
    if show_wasted and wasted and wasted > 0:
        segment += f" {RED}(~${wasted:.2f}){RESET}"
    return segment


def _cost_threshold_color(cost):
    """Magnitude band shared by a subagent-free total and the subagent share:
    green < $25, yellow < $50, red >= $50."""
    return RED if cost >= 50 else YELLOW if cost >= 25 else GREEN


_SUM_COST_THRESHOLD_YELLOW = 35  # session total with subagents >= this -> yellow
_SUM_COST_THRESHOLD_RED = 70  # session total with subagents >= this -> red


def _sum_threshold_color(cost):
    """Magnitude band for a session total that includes subagent spend.
    Breakpoints sit higher than the per-figure bands (_cost_threshold_color,
    25/50): a session that fans out to subagents runs bigger than one that does
    not, so reusing 25/50 would peg it red on routine sessions."""
    return (
        RED
        if cost >= _SUM_COST_THRESHOLD_RED
        else YELLOW
        if cost >= _SUM_COST_THRESHOLD_YELLOW
        else GREEN
    )


def format_cost(cost):
    if cost is None or cost <= 0:
        return ""
    return f"{_cost_threshold_color(cost)}${cost:.2f}{RESET}"


def format_last_turn_cost(cost):
    """Render the latest parent turn's cost in neutral grey (`last $X.XX`),
    or "" when absent or non-positive."""
    if cost is None or cost <= 0:
        return ""
    return f"{_SUBAGENT_COST_COLOR}last ${cost:.2f}{RESET}"


# The subagent share carries the per-figure magnitude bands (green/yellow/red via
# _cost_threshold_color). Its trailing "~" is the estimate marker, and its COLOR
# is the drift signal -- grey when our formula tracks the harness, else tinted by
# the DIRECTION and SEVERITY of the divergence:
#   under-estimate (our total < authoritative -- our per-figure numbers run LOW):
#     * moderate (> 4%):  caution-orange
#     * way off  (> 25%): deep red -- a structural miss (a rate hike or a new
#       billed dimension we don't model yet).
#   over-estimate (our total > authoritative -- our per-figure numbers run HIGH):
#     * moderate (> 4%):  cyan
#     * way off  (> 25%): bright pink -- our estimate is wildly high (e.g. a rate
#       CUT we haven't caught -- Anthropic dropped Opus 3x at 4.5).
# The harness bills a little that no transcript records (side calls such as
# title generation), so a small under-estimate is the normal resting state.
_SUBAGENT_COST_COLOR = "\x1b[38;5;245m"  # grey -- "~" tracks the harness
_COST_DRIFT_UNDER_COLOR = ORANGE  # under, moderate: you may pay MORE
_COST_DRIFT_UNDER_MAJOR_COLOR = "\x1b[38;5;124m"  # under, way off: deep red
_COST_DRIFT_OVER_COLOR = "\x1b[38;5;51m"  # over, moderate: cyan, you pay LESS
_COST_DRIFT_OVER_MAJOR_COLOR = "\x1b[38;5;198m"  # over, way off: bright pink
_COST_DRIFT_THRESHOLD = 0.04  # flag at all
_COST_DRIFT_MAJOR_THRESHOLD = 0.25  # "way off"


def _bounded_subagent_share(authoritative_total, our_total, subagent_cost):
    """The subagent figure to display: never more than the session total.

    While our formula's whole-session figure is at or under the harness total,
    the subagent estimate is shown as computed. When our formula over-prices
    the session (a price row gone stale), its dollars are not comparable to
    the harness total, so the share becomes our formula's subagent FRACTION of
    the harness total. With no harness total yet there is no whole to bound
    against and the estimate passes through.
    """
    if not authoritative_total or authoritative_total <= 0:
        return subagent_cost
    if our_total and our_total > authoritative_total:
        subagent_cost = authoritative_total * (subagent_cost / our_total)
    return min(subagent_cost, authoritative_total)


def format_cost_with_subagents(authoritative_total, our_total, subagent_cost):
    """Render `$total ($sub~ sub)`: the authoritative session total, then the
    part of it our formula attributes to subagents.

    The total is the harness's `total_cost_usd`, which ALREADY INCLUDES subagent
    spend (measured 2026-11-28: across 45 sessions it tracked our parent +
    subagent estimate, never the parent alone), so the subagent figure is a
    share of the total and is never added to it. The share is our formula's
    estimate walked from the agent transcripts, marked with a trailing "~",
    and bounded by the total (_bounded_subagent_share) so the display can
    never show a share larger than its whole.

    With subagents the total carries the higher session bands
    (_sum_threshold_color: green < $35, yellow < $70, red >= $70) and the share
    the per-figure bands (_cost_threshold_color).

    The "~" closes the loop on drift. `our_total` is our formula over the same
    turns the authoritative figure covers (parent + subagents), so a gap means
    our cost formula has diverged from the harness. We tint the estimate marker
    by the DIRECTION and SEVERITY of that gap: grey when it tracks the harness;
    over-estimate is cyan, escalating to bright pink past 25%; under-estimate is
    caution-orange, escalating to deep red past 25%.

    With no subagent cost the result is just the authoritative figure -- byte
    identical to the pre-subagent behavior.
    """
    if not subagent_cost or subagent_cost <= 0:
        return format_cost(authoritative_total)
    drift = 0.0
    if authoritative_total and authoritative_total > 0:
        drift = (our_total - authoritative_total) / authoritative_total
    magnitude = abs(drift)
    major = magnitude > _COST_DRIFT_MAJOR_THRESHOLD
    if magnitude <= _COST_DRIFT_THRESHOLD:
        tilde_color = _SUBAGENT_COST_COLOR  # tracks the harness
    elif drift > 0:  # over-estimate
        tilde_color = _COST_DRIFT_OVER_MAJOR_COLOR if major else _COST_DRIFT_OVER_COLOR
    else:  # under-estimate
        tilde_color = (
            _COST_DRIFT_UNDER_MAJOR_COLOR if major else _COST_DRIFT_UNDER_COLOR
        )
    subagent_cost = _bounded_subagent_share(
        authoritative_total, our_total, subagent_cost
    )
    share_color = _cost_threshold_color(subagent_cost)
    share = (
        f"{share_color}(${subagent_cost:.2f}{RESET}"
        f"{tilde_color}~{RESET}{share_color} sub){RESET}"
    )
    # The payload has not delivered a cost yet (rare): surface the estimated
    # subagent spend on its own rather than nothing.
    if not authoritative_total or authoritative_total <= 0:
        return share
    total_part = (
        f"{_sum_threshold_color(authoritative_total)}${authoritative_total:.2f}{RESET}"
    )
    return f"{total_part} {share}"

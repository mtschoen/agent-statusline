"""Context window and model-badge rendering helpers.

Pure formatting - no transcript I/O or cost calculation.

Imports:
  base -- for color constants, fmt
"""

import contextlib
import os
import re as _re

from .base import (
    CTX_DENOM,
    GREEN,
    ORANGE,
    RED,
    RESET,
    YELLOW,
    fmt,
)
from .nudge import NUDGE_THRESHOLD_TOKENS

COMPACT_BUFFER_TOKENS = 33_000
RED_MARGIN_TOKENS = 20_000
ORANGE_THRESHOLD_1M_TOKENS = 500_000  # mid-band warning for 1M-context sessions


def ctx_window_for_model(model_id):
    """Best-effort window inference for per-agent rendering. Returns 0 when the
    window is unknown -- format_context renders the denominator as `???` rather
    than asserting a wrong number.

    Fable/Mythos are natively 1M, as is the `[1m]` opt-in runtime tier. Gemini
    and Antigravity Orchestrator models run on a 1,048,576-token window. Opus
    and Sonnet went natively 1M at 4.6 (per the Claude model catalog, 2026-06);
    older versions are 200K. Haiku is 200K. A versionless opus/sonnet alias or
    an unrecognized family is unknown -> 0. Antigravity also uses this when
    its main payload does not report a positive context window size."""
    mid = (model_id or "").lower()
    if "gemini" in mid or "orchestrator" in mid:
        return 1_048_576
    if "fable" in mid or "mythos" in mid or "[1m]" in mid:
        return 1_000_000
    if _re.search(r"claude-3[.-]", mid):
        return 200_000
    for family in ("opus", "sonnet"):
        if family in mid:
            version = _version_for(mid, family)
            # A >=100 "version" is a date fragment from an id shape the regex
            # doesn't understand -- unknown, not a real version.
            if not version or float(version) >= 100:
                return 0
            return 1_000_000 if float(version) >= 4.6 else 200_000
    if "haiku" in mid:
        return 200_000
    return 0


def _parse_autocompact_override(raw_override, window_size):
    """Parse AGY_CLI_AUTO_COMPACT_OVERRIDE ('900K', '80%', '1M', '900000', 'off')
    into compact trigger token count, or None when unparseable."""
    text = (raw_override or "").strip().lower()
    if not text:
        return None
    if text in ("off", "false", "0", "none", "disable", "disabled"):
        return window_size
    with contextlib.suppress(ValueError):
        if text.endswith("%"):
            return int(window_size * float(text[:-1]) / 100.0)
        if text.endswith("k"):
            return int(float(text[:-1]) * 1_000)
        if text.endswith("m"):
            return int(float(text[:-1]) * 1_000_000)
        return int(float(text))
    return None


def format_context(ctx_used, window_size, model_id="", show_denom=True, show_pct=True):
    """`usedK / windowK (P.P%)` colored by token-anchored thresholds.

    Yellow at the wrap-nudge line (250K) for 1M models -- the context-hygiene
    caution line (threshold rationale in nudge.py), at 50% otherwise.
    1M models also get an orange mid-band at 500K so the huge yellow
    span between the caution line and auto-compact has a visible
    midpoint cue. Red at `window_size - 33K compact buffer - 20K
    headroom`; tracks CLAUDE_AUTOCOMPACT_PCT_OVERRIDE if set.

    `show_denom=False` (super-minimal compact) drops the ` / windowK` window
    size; `show_pct=False` drops the trailing `(P.P%)`. The colored used-token
    count always stays.

    An unknown window (`window_size <= 0`, e.g. ctx_window_for_model on a model
    family we don't recognize) renders `usedK / ???` in the neutral denominator
    color -- honest about not knowing, instead of asserting a wrong 200K. No
    percentage or threshold colors, since both need a real denominator.
    """
    if window_size <= 0:
        if ctx_used <= 0:
            return ""
        text = f"{CTX_DENOM}{fmt(ctx_used)}{RESET}"
        if show_denom:
            text += f" / {CTX_DENOM}???{RESET}"
        return text
    override = os.environ.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
    agy_override = os.environ.get("AGY_CLI_AUTO_COMPACT_OVERRIDE")
    compact_tokens = max(0, window_size - COMPACT_BUFFER_TOKENS)
    if override:
        with contextlib.suppress(ValueError):
            compact_tokens = int(window_size * float(override) / 100)
    elif agy_override:
        parsed_compact = _parse_autocompact_override(agy_override, window_size)
        if parsed_compact is not None:
            compact_tokens = max(0, parsed_compact)
    red_tokens = max(0, compact_tokens - RED_MARGIN_TOKENS)
    is_1m = window_size >= 1_000_000 or "[1m]" in (model_id or "")
    # The fixed 1M-tier anchors (250K yellow, 500K orange) only make sense
    # when this window's own red threshold is past them. A `[1m]`-tagged
    # model_id on a smaller PHYSICAL window (window_size disagrees with the
    # tag) would otherwise put both anchors beyond red_tokens, making them
    # unreachable -- every value from GREEN straight to RED with no warning
    # band. Fall back to the proportional (window_size // 2) formula, same as
    # the non-1M path, whenever the fixed anchor doesn't fit under this
    # window's red threshold.
    orange_applies = is_1m and red_tokens > ORANGE_THRESHOLD_1M_TOKENS
    yellow_tokens = (
        NUDGE_THRESHOLD_TOKENS
        if is_1m and red_tokens > NUDGE_THRESHOLD_TOKENS
        else window_size // 2
    )
    if ctx_used >= red_tokens:
        ctx_color = RED
    elif orange_applies and ctx_used >= ORANGE_THRESHOLD_1M_TOKENS:
        ctx_color = ORANGE
    elif ctx_used >= yellow_tokens:
        ctx_color = YELLOW
    else:
        ctx_color = GREEN
    text = f"{ctx_color}{fmt(ctx_used)}{RESET}"
    if show_denom:
        text += f" / {CTX_DENOM}{fmt(window_size)}{RESET}"
    if show_pct:
        text += f" ({ctx_color}{100.0 * ctx_used / window_size:.1f}%{RESET})"
    return text


# Model-family badge: substring match -> short label + ANSI color. Distinct
# from threshold green/yellow/red and the cache identity teal/orange so a
# coloured badge never reads as a warning or a metric. Shared by the main and
# subagent statuslines.
_MODEL_BADGES = [
    (("orchestrator",), "orchestrator", "\x1b[38;5;111m"),  # sky blue
    (("opus",), "opus", "\x1b[35m"),  # magenta
    (("sonnet",), "sonnet", "\x1b[36m"),  # cyan
    (("haiku",), "haiku", "\x1b[34m"),  # blue
    (("fable",), "fable", "\x1b[32m"),  # green
    # Qwen model families (for Qwen Code port)
    (("qwen-coder", "qwen2.5-coder"), "qwen-coder", "\x1b[96m"),  # bright cyan
    (("qwen",), "qwen", "\x1b[94m"),  # bright blue
    # Gemini (Antigravity CLI): size/tier variants get their own colors below in
    # _GEMINI_VARIANT_COLORS; this entry is the bright-green fallback for a
    # variant none of those cover (e.g. a bare "Gemini" or "Ultra" id).
    (("gemini",), "gemini", "\x1b[92m"),  # bright green
]

# Gemini ids may be space-separated ("Gemini 4 Carbon (High)", "Gemini 3.5 Flash
# (High)") or slug-form ("gemini-4-carbon-high"), so version extraction gets its
# own pattern rather than reusing _version_for.
_GEMINI_VERSION_RE = _re.compile(r"gemini[\s-]?(\d+(?:\.\d+)?)")
_GEMINI_TIER_RE = _re.compile(r"\(([^)]+)\)")
_SLUG_EFFORT_RE = _re.compile(r"(?:^|[\s-])(low|medium|high|xhigh|max)$")
_EFFORT_LABELS = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}
_GEMINI_ELEMENT_VARIANTS = ("carbon", "neon", "argon", "hydrogen")
_ORCHESTRATOR_VARIANTS = (*_GEMINI_ELEMENT_VARIANTS, "opus", "sonnet", "haiku", "fable")
_GEMINI_VARIANT_COLORS = {
    "carbon": "\x1b[38;5;213m",  # bright orchid -- heavy Gemini 4 tier
    "neon": "\x1b[38;5;177m",  # bright violet -- flagship Gemini 4 tier
    "argon": "\x1b[96m",  # bright cyan -- balanced Gemini 4 tier
    "hydrogen": "\x1b[38;5;228m",  # pale bright yellow -- fast Gemini 4 tier
    "flash": "\x1b[93m",  # bright yellow -- fast legacy tier
    "pro": "\x1b[95m",  # bright magenta -- flagship legacy tier
}


def _version_for(mid, key):
    """Extract a dotted version following the family `key` in a model id, e.g.
    `claude-opus-4-8` -> "4.8", `claude-fable-5` -> "5", and `claude opus 5.5`
    -> "5.5". Returns "" when no version component is present (e.g. `opus`).
    """
    match = _re.search(rf"{key}[\s-]+(\d+)(?:[.-](\d+))?", mid)
    if not match:
        return ""
    major, minor = match.group(1), match.group(2)
    return f"{major}.{minor}" if minor else major


def _qwen_version_for(mid):
    """Extract version from Qwen model names like 'qwen-3-235b' -> '3',
    'qwen2.5-72b' -> '2.5'. Returns "" when no version is found."""
    match = _re.search(r"qwen[-_]?(\d+(?:\.\d+)?)", mid)
    return match.group(1) if match else ""


def _qwen_size_for(mid):
    """Extract parameter size from Qwen model names like 'qwen-3-235b' -> '235b',
    'qwen-3-32b' -> '32b'. Returns "" when no size suffix is found."""
    match = _re.search(r"(\d+[bBmM])(?:[-_]|$)", mid)
    return match.group(1).lower() if match else ""


def _gemini_version_for(mid):
    """Extract a dotted version from a lowercased Gemini id, e.g.
    'gemini 3.5 flash (high)' -> '3.5'. Returns "" when no version is present."""
    match = _GEMINI_VERSION_RE.search(mid)
    return match.group(1) if match else ""


def _gemini_variant_for(mid):
    """Extract the Gemini size/tier variant from a lowercased model id.
    Element modifiers (carbon/neon/argon/hydrogen) are checked before pro/flash
    so slug ids like 'gemini-pro-orchestrator-neon' resolve their element tier."""
    variants = (
        _ORCHESTRATOR_VARIANTS
        if "orchestrator" in mid
        else (*_GEMINI_ELEMENT_VARIANTS, "flash", "pro")
    )
    for variant in variants:
        if variant in mid:
            return variant
    return ""


def _gemini_tier_for(raw_model_id, effort=""):
    """Extract Antigravity's reasoning tier ('Gemini 4 Carbon (High)' -> 'High',
    'gemini-4-carbon-high' -> 'High') from the raw model id or explicit `effort`.
    Parenthesized element names like 'Orchestrator (Carbon)' are skipped because
    the element is already folded into the badge label."""
    raw_text = str(raw_model_id or "")
    variants = (
        _ORCHESTRATOR_VARIANTS
        if "orchestrator" in raw_text.lower()
        else _GEMINI_ELEMENT_VARIANTS
    )
    for match in _GEMINI_TIER_RE.finditer(raw_text):
        candidate = match.group(1).strip()
        if candidate and candidate.lower() not in variants:
            return candidate
    slug_match = _SLUG_EFFORT_RE.search(raw_text.lower())
    if slug_match:
        return _EFFORT_LABELS[slug_match.group(1)]
    explicit = str(effort or "").strip()
    if explicit:
        return _EFFORT_LABELS.get(explicit.lower(), explicit)
    return ""


def _append_tier_tag(badge, tier):
    if not tier:
        return badge
    return f"{badge} {CTX_DENOM}({tier}){RESET}"


def _format_orchestrator_badge(mid, raw_model_id, color, label, effort=""):
    variant = _gemini_variant_for(mid)
    full_label = f"{label}-{variant}" if variant else label
    badge = f"{color}{full_label}{RESET}"
    return _append_tier_tag(badge, _gemini_tier_for(raw_model_id, effort))


def _format_gemini_badge(mid, raw_model_id, fallback_color, fallback_label, effort=""):
    """Gemini family badge: element and legacy tiers get distinct colors, while
    unrecognized variants fall back to the plain green 'gemini' entry. Gemini 4
    element modifiers render as `gemini4-carbon (High)` (version before the
    element modifier, matching 'Gemini 4 Carbon'); legacy Flash/Pro keep
    `gemini-flash3.5` / `gemini-pro2.0`."""
    version = _gemini_version_for(mid)
    variant = _gemini_variant_for(mid)
    color = _GEMINI_VARIANT_COLORS.get(variant, fallback_color)
    if variant in _GEMINI_ELEMENT_VARIANTS:
        text = f"gemini{version}-{variant}"
    elif variant:
        text = f"gemini-{variant}{version}"
    else:
        text = f"{fallback_label}{version}"
    badge = f"{color}{text}{RESET}"
    return _append_tier_tag(badge, _gemini_tier_for(raw_model_id, effort))


def format_model_badge(model_id, display_name: object = "", effort=""):
    """Colored short model-family badge, e.g. magenta `opus4.8[1m]` or orchid
    `gemini4-carbon (High)`.

    Inserts the version when the id carries one and appends the `[1m]`
    runtime-tier suffix or Antigravity `(High)` reasoning tier when present. An
    empty id returns "" so the caller can omit the segment.
    """
    if not model_id:
        return ""
    mid = model_id.lower()
    suffix = "[1m]" if "[1m]" in mid else ""
    for keys, label, color in _MODEL_BADGES:
        for key in keys:
            if key in mid:
                if key.startswith("qwen"):
                    version = _qwen_version_for(mid)
                    size = _qwen_size_for(mid)
                    size_part = f"·{size}" if size else ""
                    return f"{color}{label}{version}{size_part}{RESET}"
                if key == "orchestrator":
                    return _format_orchestrator_badge(
                        mid, model_id, color, label, effort
                    )
                if key == "gemini":
                    return _format_gemini_badge(mid, model_id, color, label, effort)
                version = _version_for(mid, key)
                badge = f"{color}{label}{version}{suffix}{RESET}"
                return _append_tier_tag(badge, _gemini_tier_for(model_id, effort))
    fallback = str(display_name or "").strip() or _re.sub(r"^claude-", "", model_id)
    return f"{CTX_DENOM}{fallback or '?'}{RESET}"

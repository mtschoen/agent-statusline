"""Verify the Gemini (Antigravity CLI) model-badge extension in badge.py:
flash/pro get distinct colors, the parenthesized reasoning tier renders as a
separate suffix tag, and none of the existing Claude/Qwen badge behavior
(covered by scripts/verify_badge.py) is disturbed.

Run from anywhere; imports from agent-statusline by path.
"""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from statusline_lib.badge import (
    _GEMINI_VARIANT_COLORS,
    _gemini_tier_for,
    _gemini_variant_for,
    _gemini_version_for,
    ctx_window_for_model,
    format_context,
    format_model_badge,
)
from statusline_lib.base import CTX_DENOM, GREEN, RED, RESET


def _check_gemini_version_for(failures):
    if _gemini_version_for("gemini 3.5 flash (high)") != "3.5":
        failures.append(
            "_gemini_version_for: 'gemini 3.5 flash (high)' should yield '3.5'"
        )
    if _gemini_version_for("gemini-2 pro") != "2":
        failures.append("_gemini_version_for: hyphenated id should still extract '2'")
    if _gemini_version_for("gemini flash") != "":
        failures.append("_gemini_version_for: no version present should yield ''")


def _check_gemini_variant_for(failures):
    if _gemini_variant_for("gemini 3.5 flash (high)") != "flash":
        failures.append("_gemini_variant_for: should detect 'flash'")
    if _gemini_variant_for("gemini 3.0 pro") != "pro":
        failures.append("_gemini_variant_for: should detect 'pro'")
    if _gemini_variant_for("gemini 3.0 ultra") != "":
        failures.append("_gemini_variant_for: unrecognized variant should yield ''")


def _check_gemini_tier_for(failures):
    if _gemini_tier_for("Gemini 3.5 Flash (High)") != "High":
        failures.append("_gemini_tier_for: should extract 'High' with original casing")
    if _gemini_tier_for("Gemini 3.5 Flash") != "":
        failures.append("_gemini_tier_for: no parens should yield ''")
    if _gemini_tier_for(None) != "":
        failures.append("_gemini_tier_for: None should yield '' (no crash)")


def _check_format_model_badge_gemini_flash(failures):
    badge = format_model_badge("Gemini 3.5 Flash (High)", "Gemini 3.5 Flash (High)")
    if "gemini-flash" not in badge:
        failures.append(
            f"format_model_badge: gemini-flash label missing, got {badge!r}"
        )
    if "3.5" not in badge:
        failures.append(f"format_model_badge: gemini version missing, got {badge!r}")
    if _GEMINI_VARIANT_COLORS["flash"] not in badge:
        failures.append(
            f"format_model_badge: gemini flash should use its own color, got {badge!r}"
        )
    if "(High)" not in badge:
        failures.append(
            f"format_model_badge: reasoning tier tag missing, got {badge!r}"
        )
    if CTX_DENOM not in badge:
        failures.append(
            f"format_model_badge: tier tag should use the mauve tag color, got {badge!r}"
        )
    # The tier must be a separate tag, not fused into the badge label/name.
    if "flash3.5(high)" in badge.lower().replace(" ", ""):
        failures.append(
            f"format_model_badge: tier should not be fused into the badge name, got {badge!r}"
        )


def _check_format_model_badge_gemini_pro(failures):
    badge = format_model_badge("gemini-2.0-pro")
    if "gemini-pro" not in badge:
        failures.append(f"format_model_badge: gemini-pro label missing, got {badge!r}")
    if _GEMINI_VARIANT_COLORS["pro"] not in badge:
        failures.append(
            f"format_model_badge: gemini pro should use its own color, got {badge!r}"
        )
    if _GEMINI_VARIANT_COLORS["flash"] in badge:
        failures.append(
            f"format_model_badge: pro badge must not use the flash color, got {badge!r}"
        )


def _check_format_model_badge_gemini_unknown_variant(failures):
    badge = format_model_badge("Gemini 3.0 Ultra")
    if "gemini" not in badge:
        failures.append(
            f"format_model_badge: unrecognized-variant gemini id should still say gemini, got {badge!r}"
        )
    if "gemini-flash" in badge or "gemini-pro" in badge:
        failures.append(
            f"format_model_badge: unrecognized variant must not claim flash/pro, got {badge!r}"
        )


def _check_format_model_badge_gemini_no_tier(failures):
    badge = format_model_badge("Gemini 3.5 Flash")
    if "(" in badge:
        failures.append(
            f"format_model_badge: no reasoning tier present should omit the tag, got {badge!r}"
        )
    if RESET not in badge:
        failures.append("format_model_badge: colored output must reset")


def _check_claude_and_qwen_untouched(failures):
    # Spot-check a couple of non-gemini families to guard against the new
    # gemini branch leaking into existing matches.
    if "opus" not in format_model_badge("claude-opus-4-8"):
        failures.append("format_model_badge: claude opus badge regressed")
    if "qwen-coder" not in format_model_badge("qwen2.5-coder-32b"):
        failures.append("format_model_badge: qwen-coder badge regressed")


def _check_gemini4_and_orchestrator(failures):
    for raw_id, expected_label, variant in (
        ("Gemini 4 Carbon (High)", "gemini4-carbon", "carbon"),
        ("Gemini 4 Neon (Medium)", "gemini4-neon", "neon"),
        ("Gemini 4 Argon (Medium)", "gemini4-argon", "argon"),
        ("Gemini 4 Hydrogen (Low)", "gemini4-hydrogen", "hydrogen"),
        ("gemini-4-carbon-high", "gemini4-carbon", "carbon"),
    ):
        badge = format_model_badge(raw_id, raw_id)
        if expected_label not in badge:
            failures.append(f"expected {expected_label!r} in {badge!r} for {raw_id!r}")
        if _GEMINI_VARIANT_COLORS[variant] not in badge:
            failures.append(f"expected {variant} color in {badge!r}")
    # Explicit effort parameter when model id omits parens/slug suffix.
    badge_with_effort = format_model_badge("Gemini 4 Carbon", effort="high")
    if "gemini4-carbon" not in badge_with_effort or "(High)" not in badge_with_effort:
        failures.append(f"expected effort fallback '(High)' in {badge_with_effort!r}")
    # Orchestrator badges fold element modifier without duplicating '(Carbon)'.
    for variant in ("Carbon", "Opus", "Sonnet", "Haiku", "Fable"):
        badge = format_model_badge(f"Orchestrator ({variant})")
        if f"orchestrator-{variant.lower()}" not in badge or f"({variant})" in badge:
            failures.append(f"unexpected Orchestrator ({variant}) badge: {badge!r}")
    orch_plain = format_model_badge("Orchestrator")
    if "orchestrator" not in orch_plain:
        failures.append(f"unexpected plain orchestrator badge: {orch_plain!r}")
    # Space-separated Claude via Antigravity.
    claude_agy = format_model_badge("Claude Opus 5.5 (High)")
    if "opus5.5" not in claude_agy or "(High)" not in claude_agy:
        failures.append(
            f"expected opus5.5 (High) for Claude via AGY, got {claude_agy!r}"
        )
    # Window inference + AGY_CLI_AUTO_COMPACT_OVERRIDE.
    if ctx_window_for_model("Gemini 4 Carbon (High)") != 1_048_576:
        failures.append("ctx_window_for_model should return 1,048,576 for Gemini 4")
    if ctx_window_for_model("Orchestrator (Neon)") != 1_048_576:
        failures.append("ctx_window_for_model should return 1,048,576 for Orchestrator")
    if ctx_window_for_model("Claude Opus 5.5 (High)") != 1_000_000:
        failures.append(
            "ctx_window_for_model should return 1,000,000 for Claude Opus 5.5"
        )
    saved = os.environ.get("AGY_CLI_AUTO_COMPACT_OVERRIDE")
    try:
        for raw_val, used, expect_color in (
            ("900K", 885_000, RED),
            ("80%", 830_000, RED),
            ("1M", 985_000, RED),
            ("900000", 885_000, RED),
            ("off", 100_000, GREEN),
            ("   ", 100_000, GREEN),
            ("bogus", 100_000, GREEN),
        ):
            os.environ["AGY_CLI_AUTO_COMPACT_OVERRIDE"] = raw_val
            rendered = format_context(used, 1_048_576)
            if expect_color not in rendered:
                failures.append(
                    f"AGY_CLI_AUTO_COMPACT_OVERRIDE={raw_val!r} at {used}: got {rendered!r}"
                )
    finally:
        if saved is None:
            os.environ.pop("AGY_CLI_AUTO_COMPACT_OVERRIDE", None)
        else:
            os.environ["AGY_CLI_AUTO_COMPACT_OVERRIDE"] = saved


def _check_agy_model_selection_precedence(failures):
    from statusline_lib.agy import resolve_agy_model

    base = "Orchestrator (Neon)"
    carbon = "Gemini 4 Carbon (High)"
    with TemporaryDirectory() as temporary:
        settings = Path(temporary) / "settings.json"
        for contents, config, previous, selected, expected in (
            ("{broken", None, "", "", base),
            ("[]", [], "None", "gemini-4-carbon-high", "Orchestrator (Carbon)"),
            (
                '{"model":"Claude Opus 5.5"}',
                None,
                base,
                "Claude Opus 5.5",
                "Claude Opus 5.5",
            ),
            ("{}", {}, base, "Orchestrator (Opus)", "Orchestrator (Opus)"),
            (
                "{}",
                {"planner": carbon},
                "Claude Opus 5.5",
                "Orchestrator (Neon)",
                "Orchestrator (Carbon)",
            ),
            (
                "{}",
                {
                    "planner": {"id": "Gemini 4 Carbon", "effort": "High"},
                    "executor": carbon,
                },
                "None",
                "Gemini 4 Neon (High)",
                carbon,
            ),
        ):
            settings.write_text(contents, encoding="utf-8")
            result = resolve_agy_model(
                {"model": {"id": base, "display_name": base}, "orchestrator": config},
                {"selected_model": selected, "selected_model_from": previous},
                settings,
            )
            if result != (expected, expected, ""):
                failures.append(
                    f"model precedence: {(contents, config, previous, selected)!r}: {result!r}"
                )


def check(failures):
    _check_gemini_version_for(failures)
    _check_gemini_variant_for(failures)
    _check_gemini_tier_for(failures)
    _check_format_model_badge_gemini_flash(failures)
    _check_format_model_badge_gemini_pro(failures)
    _check_format_model_badge_gemini_unknown_variant(failures)
    _check_format_model_badge_gemini_no_tier(failures)
    _check_claude_and_qwen_untouched(failures)
    _check_gemini4_and_orchestrator(failures)
    _check_agy_model_selection_precedence(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Gemini model-badge extension verified, Claude/Qwen badges unaffected")


if __name__ == "__main__":
    main()

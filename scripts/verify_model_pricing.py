"""Verify per-request and per-version pricing for Haiku 5.5, Fable/Mythos 5.2,
and Sonnet 5.5 across direct turn pricing, transcript walks, incremental
folding, burn-rate spend, and the turn costs behind the pace hourly buckets.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from statusline_lib.burnrate import _spend_from_path
from statusline_lib.cost import (
    _cost_for_turn,
    _price_row,
    _rates_for,
    fold_transcript_lines,
    new_walk_accumulator,
    summarize_walk,
    walk_transcript,
)


def _approx(actual, expected, tol=1e-9):
    return abs(actual - expected) <= tol


def _assert_usd(failures, label, actual, expected, tol=1e-9):
    if not _approx(actual, expected, tol):
        failures.append(f"{label}: got {actual!r}, expected {expected!r}")


def _turn_line(mid, model, usage, ts):
    entry = {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "id": mid,
            "model": model,
            "usage": usage,
        },
    }
    return json.dumps(entry)


def _check_haiku_tier_boundaries(failures):
    for model in ("claude-haiku-5-5", "claude-haiku-5.5"):
        if _price_row(model) != (0.10, 0.50, 0.1):
            failures.append(f"{model} default _price_row: {_price_row(model)!r}")
        if _rates_for(model) != (0.10, 0.50):
            failures.append(f"{model} _rates_for: {_rates_for(model)!r}")
        if _price_row(model, {"input_tokens": 100_000}) != (0.10, 0.50, 0.1):
            failures.append(f"{model} 100k _price_row should stay low-tier")
        if _price_row(model, {"input_tokens": 100_001}) != (0.50, 2.50, 0.1):
            failures.append(f"{model} 100,001 _price_row should select high-tier")

    cases = [
        ("haiku-5.5 input 99,999", {"input_tokens": 99_999}, 0.0099999),
        ("haiku-5.5 input 100,000", {"input_tokens": 100_000}, 0.01),
        ("haiku-5.5 input 100,001", {"input_tokens": 100_001}, 0.0500005),
        ("haiku-5.5 read 100,000", {"cache_read_input_tokens": 100_000}, 0.001),
        ("haiku-5.5 read 100,001", {"cache_read_input_tokens": 100_001}, 0.00500005),
        (
            "haiku-5.5 input+read 100,001",
            {"input_tokens": 20_000, "cache_read_input_tokens": 80_001},
            20_000 * 0.50 / 1e6 + 80_001 * 0.05 / 1e6,
        ),
        (
            "haiku-5.5 flat write 100,000",
            {"cache_creation_input_tokens": 100_000},
            0.0125,
        ),
        (
            "haiku-5.5 flat write 100,001",
            {"cache_creation_input_tokens": 100_001},
            0.062500625,
        ),
        (
            "haiku-5.5 1h breakdown write 100,000",
            {"cache_creation": {"ephemeral_1h_input_tokens": 100_000}},
            0.02,
        ),
        (
            "haiku-5.5 1h breakdown write 100,001",
            {"cache_creation": {"ephemeral_1h_input_tokens": 100_001}},
            0.100001,
        ),
        (
            "haiku-5.5 mixed 5m/1h breakdown 100,000",
            {
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 60_000,
                    "ephemeral_1h_input_tokens": 40_000,
                }
            },
            0.0155,
        ),
        (
            "haiku-5.5 mixed 5m/1h breakdown 100,001",
            {
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 60_000,
                    "ephemeral_1h_input_tokens": 40_001,
                }
            },
            0.077501,
        ),
        (
            "haiku-5.5 flat total + breakdown not double-counted (90k prompt)",
            {
                "input_tokens": 10_000,
                "cache_creation_input_tokens": 80_000,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 30_000,
                    "ephemeral_1h_input_tokens": 50_000,
                },
            },
            0.01475,
        ),
        (
            "haiku-5.5 output excluded from prompt threshold",
            {"input_tokens": 100_000, "output_tokens": 50_000},
            0.035,
        ),
    ]
    for label, usage, expected in cases:
        _assert_usd(
            failures, label, _cost_for_turn(usage, "claude-haiku-5-5"), expected
        )


def _assert_model_mtok_rates(failures, models, rates):
    inp, out, read, write_5m, write_1h = rates
    for model in models:
        _assert_usd(
            failures,
            f"{model} 1M input",
            _cost_for_turn({"input_tokens": 1_000_000}, model),
            inp,
        )
        _assert_usd(
            failures,
            f"{model} 1M output",
            _cost_for_turn({"output_tokens": 1_000_000}, model),
            out,
        )
        _assert_usd(
            failures,
            f"{model} 1M read",
            _cost_for_turn({"cache_read_input_tokens": 1_000_000}, model),
            read,
        )
        _assert_usd(
            failures,
            f"{model} 1M 5m write",
            _cost_for_turn(
                {"cache_creation": {"ephemeral_5m_input_tokens": 1_000_000}}, model
            ),
            write_5m,
        )
        _assert_usd(
            failures,
            f"{model} 1M 1h write",
            _cost_for_turn(
                {"cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}}, model
            ),
            write_1h,
        )


def _check_per_million_rates_and_web_search(failures):
    _assert_model_mtok_rates(
        failures,
        (
            "claude-fable-5-2",
            "claude-fable-5.2",
            "claude-mythos-5-2",
            "claude-mythos-5.2",
        ),
        (8.0, 40.0, 0.20, 10.0, 16.0),
    )
    _assert_model_mtok_rates(
        failures,
        ("claude-sonnet-5-5", "claude-sonnet-5.5"),
        (2.0, 10.0, 0.10, 2.50, 4.0),
    )

    low_5m = _cost_for_turn(
        {"cache_creation": {"ephemeral_5m_input_tokens": 80_000}}, "claude-haiku-5-5"
    )
    low_1h = _cost_for_turn(
        {"cache_creation": {"ephemeral_1h_input_tokens": 80_000}}, "claude-haiku-5-5"
    )
    _assert_usd(failures, "haiku-5.5 low 5m per-MTok", low_5m / 0.08, 0.125)
    _assert_usd(failures, "haiku-5.5 low 1h per-MTok", low_1h / 0.08, 0.20)

    high_5m = _cost_for_turn(
        {"cache_creation": {"ephemeral_5m_input_tokens": 1_000_000}}, "claude-haiku-5-5"
    )
    high_1h = _cost_for_turn(
        {"cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}}, "claude-haiku-5-5"
    )
    _assert_usd(failures, "haiku-5.5 high 5m per-MTok", high_5m, 0.625)
    _assert_usd(failures, "haiku-5.5 high 1h per-MTok", high_1h, 1.00)

    low_ws = _cost_for_turn(
        {"input_tokens": 50_000, "server_tool_use": {"web_search_requests": 1}},
        "claude-haiku-5-5",
    )
    high_ws = _cost_for_turn(
        {"input_tokens": 100_001, "server_tool_use": {"web_search_requests": 2}},
        "claude-haiku-5-5",
    )
    _assert_usd(failures, "haiku-5.5 low-tier + 1 web search", low_ws, 0.005 + 0.01)
    _assert_usd(
        failures, "haiku-5.5 high-tier + 2 web searches", high_ws, 0.0500005 + 0.02
    )


def _check_synthetic_sightings(failures):
    # Synthetic two-request reconstructions preserving the issue's aggregate token
    # counts without combining them into a single >100k-prompt request.
    sighting_1_req_a = {
        "input_tokens": 2,
        "cache_creation_input_tokens": 60_740,
        "cache_creation": {"ephemeral_1h_input_tokens": 60_740},
        "output_tokens": 578,
    }
    sighting_1_req_b = {
        "input_tokens": 2,
        "cache_read_input_tokens": 47_930,
        "output_tokens": 0,
    }
    cost_1 = _cost_for_turn(sighting_1_req_a, "claude-haiku-5-5") + _cost_for_turn(
        sighting_1_req_b, "claude-haiku-5-5"
    )
    _assert_usd(failures, "synthetic sighting 1 (a0631518102c101dc)", cost_1, 0.0129167)

    sighting_2_req_a = {
        "input_tokens": 2,
        "cache_creation_input_tokens": 58_255,
        "cache_creation": {"ephemeral_1h_input_tokens": 58_255},
        "output_tokens": 428,
    }
    sighting_2_req_b = {
        "input_tokens": 2,
        "cache_read_input_tokens": 54_324,
        "output_tokens": 0,
    }
    cost_2 = _cost_for_turn(sighting_2_req_a, "claude-haiku-5-5") + _cost_for_turn(
        sighting_2_req_b, "claude-haiku-5-5"
    )
    _assert_usd(
        failures,
        "synthetic sighting 2 (arowprobe-ee7305c67f983d4b)",
        cost_2,
        0.01240864,
    )


def _build_fixture_lines():
    u_p1 = {
        "input_tokens": 10_000,
        "cache_read_input_tokens": 20_000,
        "cache_creation_input_tokens": 30_000,
        "cache_creation": {"ephemeral_1h_input_tokens": 30_000},
        "output_tokens": 1_000,
    }
    u_p2 = {
        "input_tokens": 5_000,
        "cache_read_input_tokens": 10_000,
        "cache_creation_input_tokens": 100_000,
        "cache_creation": {"ephemeral_1h_input_tokens": 100_000},
        "output_tokens": 2_000,
    }
    u_p3 = {
        "input_tokens": 4_000,
        "cache_read_input_tokens": 50_000,
        "cache_creation_input_tokens": 0,
        "output_tokens": 500,
    }
    parent_lines = [
        _turn_line("p1", "claude-haiku-5-5", u_p1, "2026-11-16T15:05:00.000Z"),
        _turn_line("p1", "claude-haiku-5-5", u_p1, "2026-11-16T15:05:01.000Z"),
        _turn_line("p2", "claude-haiku-5-5", u_p2, "2026-11-16T16:10:00.000Z"),
        _turn_line("p3", "", u_p3, "2026-11-16T16:20:00.000Z"),
    ]
    subagent_lines = [
        _turn_line(
            "s1",
            "claude-haiku-5-5",
            {
                "input_tokens": 2,
                "cache_creation_input_tokens": 60_740,
                "cache_creation": {"ephemeral_1h_input_tokens": 60_740},
                "output_tokens": 578,
            },
            "2026-11-16T15:10:00.000Z",
        ),
        _turn_line(
            "s2",
            "claude-haiku-5-5",
            {"input_tokens": 2, "cache_read_input_tokens": 47_930, "output_tokens": 0},
            "2026-11-16T15:11:00.000Z",
        ),
    ]
    return parent_lines, subagent_lines


def _check_transcript_consumers(failures):
    parent_lines, subagent_lines = _build_fixture_lines()
    with tempfile.TemporaryDirectory(prefix="model-pricing-") as tmp:
        parent_path = os.path.join(tmp, "sess.jsonl")
        with open(parent_path, "w", encoding="utf-8") as f:
            f.write("\n".join(parent_lines) + "\n")
        sub_dir = os.path.join(tmp, "sess", "subagents")
        os.makedirs(sub_dir)
        sub_path = os.path.join(sub_dir, "agent-a0631518102c101dc.jsonl")
        with open(sub_path, "w", encoding="utf-8") as f:
            f.write("\n".join(subagent_lines) + "\n")

        full = walk_transcript(parent_path, include_subagents=True)
        _assert_usd(failures, "walk parent_cost", full["parent_cost"], 0.11685)
        _assert_usd(failures, "walk subagent_cost", full["subagent_cost"], 0.0129167)
        _assert_usd(failures, "walk total cost", full["cost"], 0.1297667)
        _assert_usd(failures, "walk input_cost", full["input_cost"], 0.0039004)
        _assert_usd(failures, "walk read_cost", full["read_cost"], 0.0016793)
        _assert_usd(failures, "walk write_cost", full["write_cost"], 0.118148)
        _assert_usd(failures, "walk output_cost", full["output_cost"], 0.006039)
        if full["ttl_evictions"] != 1:
            failures.append(f"walk ttl_evictions: {full['ttl_evictions']!r} != 1")
        _assert_usd(failures, "walk ttl_wasted", full["ttl_wasted"], 0.095)

        parent_only = walk_transcript(parent_path, include_subagents=False)
        acc = new_walk_accumulator()
        acc["track_evictions"] = True
        acc["track_user_prompts"] = True
        seen_ids = set()
        for line in parent_lines:
            fold_transcript_lines([line], acc, seen_ids)
        folded = summarize_walk(acc, acc["cost"])
        if folded != parent_only:
            failures.append(f"incremental fold {folded!r} != walk {parent_only!r}")
        _assert_usd(failures, "folded cost", folded["cost"], 0.11685)
        _assert_usd(failures, "folded ttl_wasted", folded["ttl_wasted"], 0.095)

        win_start = datetime(2026, 11, 16, 15, 0, 0, tzinfo=timezone.utc).timestamp()
        spend = _spend_from_path(parent_path, set(), win_start)
        _assert_usd(failures, "_spend_from_path parent", spend, 0.11685)

    # The hourly pace series now comes from agent-walker, whose fixtures pin
    # its own prices; these pin the statusline's price for the same turns.
    # p3 has no model, so it is priced with the carried-forward Haiku 5.5.
    usages = {
        json.loads(line)["message"]["id"]: json.loads(line)["message"]["usage"]
        for line in parent_lines
    }
    hour_0 = _cost_for_turn(usages["p1"], "claude-haiku-5-5")
    hour_1 = _cost_for_turn(usages["p2"], "claude-haiku-5-5") + _cost_for_turn(
        usages["p3"], "claude-haiku-5-5"
    )
    _assert_usd(failures, "hour 0 turn cost", hour_0, 0.0077)
    _assert_usd(failures, "hour 1 turn costs", hour_1, 0.10915)


def check(failures):
    _check_haiku_tier_boundaries(failures)
    _check_per_million_rates_and_web_search(failures)
    _check_synthetic_sightings(failures)
    _check_transcript_consumers(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print(
        "OK: Haiku 5.5 request tiers, Fable/Mythos 5.2, and Sonnet 5.5 price accurately"
    )


if __name__ == "__main__":
    main()

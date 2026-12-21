"""Verify Antigravity-specific dispatch through the shared Claude renderer."""

import json
import os
import re
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from _render_fixture_helpers import isolate_home

_HOME = isolate_home("verify-agy-dispatch-")

from statusline_lib import walk_transcript
from statusline_lib.render_claude import render_claude_statusline, transcript_path_for


def _run_main(payload):
    with patch.dict(os.environ, COLUMNS=""):
        try:
            walk = walk_transcript(transcript_path_for(payload), include_subagents=True)
            cwd = (payload.get("workspace") or {}).get("current_dir") or ""
            return render_claude_statusline(payload, cwd, walk, time.time()), None
        except Exception as exc:
            return "", exc


_UNREADABLE_TRANSCRIPT = os.path.join(_HOME, "missing.jsonl")
_TEXT_ENCODING = "utf-8"

_CLAUDE_CURRENT_USAGE = {
    "input_tokens": 4917,
    "output_tokens": 254,
    "cache_creation_input_tokens": 1000,
    "cache_read_input_tokens": 40000,
}


def _claude_payload(**overrides):
    payload = {
        "session_id": "claude-session-1",
        "workspace": {"project_dir": "", "current_dir": ""},
        "model": {"id": "claude-opus-4-8", "display_name": "Opus 4.8"},
        "context_window": {
            "context_window_size": 200_000,
            "current_usage": _CLAUDE_CURRENT_USAGE,
        },
        "cost": {"total_cost_usd": 1.23},
        "rate_limits": {
            "five_hour": {"used_percentage": 12.0, "resets_at": 9_999_999_999},
        },
        "transcript_path": _UNREADABLE_TRANSCRIPT,
    }
    payload.update(overrides)
    return payload


def _agy_payload(**overrides):
    payload = {
        "session_id": "agy-session-1",
        "product": "antigravity",
        "workspace": {"project_dir": "", "current_dir": ""},
        "model": {
            "id": "Gemini 3.5 Flash (High)",
            "display_name": "Gemini 3.5 Flash (High)",
        },
        "context_window": {
            "context_window_size": 1_048_576,
            "current_usage": {
                "input_tokens": 100,
                "output_tokens": 10,
                "cache_creation_input_tokens": 500,
                "cache_read_input_tokens": 2000,
            },
        },
        "quota": {
            "gemini-5h": {
                "remaining_fraction": 0.5,
                "reset_time": "2099-01-01T00:00:00Z",
                "reset_in_seconds": 999_999_999,
            },
        },
        "transcript_path": _UNREADABLE_TRANSCRIPT,
    }
    payload.update(overrides)
    return payload


def _check_claude_payload_broken_walk_renders_no_cache_field(failures):
    out, exc = _run_main(_claude_payload())
    if exc or "turn" in out or "hit" in out:
        failures.append(f"Claude broken walk must omit cache: {out!r}, {exc!r}")


def _check_agy_payload_renders_turn_marked_cache(failures):
    folder = Path(_HOME) / ".gemini" / "antigravity-cli"
    folder.mkdir(parents=True, exist_ok=True)
    cached_at = 1_900_000_000
    (folder / ".statusline-fable-quota-cache.json").write_text(
        json.dumps({"cached_at_unix": cached_at, "used_percentage": 25}),
        encoding=_TEXT_ENCODING,
    )
    with (
        patch.dict(
            os.environ,
            STATUSLINE_PLATFORM="antigravity",
            STATUSLINE_COMPACT="never",
            STATUSLINE_FABLE_QUOTA="on",
            STATUSLINE_FABLE_QUOTA_HOST="quota.example",
        ),
        patch("statusline_lib.fable_quota._now_unix", return_value=cached_at),
    ):
        for rate_limits in (None, _claude_payload()["rate_limits"]):
            out, exc = _run_main(_agy_payload(rate_limits=rate_limits))
            if exc or "turn" not in out or "hit" not in out or "fable:" in out:
                failures.append(
                    f"Antigravity must show turn cache and hit%, but no Fable quota "
                    f"with rate_limits={rate_limits!r}: {out!r}, {exc!r}"
                )


def _check_agy_quota_never_hides_hottest_5h_window(failures):
    quota = {
        key: {"remaining_fraction": fraction, "reset_time": "2099-01-01T00:00:00Z"}
        for key, fraction in (
            ("gemini-5h", 0.05),
            ("gemini-weekly", 0.9),
            ("3p-5h", 0.95),
            ("3p-weekly", 0.04),
        )
    }
    out, exc = _run_main(_agy_payload(quota=quota))
    before, marker, after = out.partition("5h: ")
    five_hour, weekly_marker, weekly = after.partition("wk:")
    if exc or not (
        marker
        and weekly_marker
        and "95%" in five_hour
        and "96%" in weekly
        and "(3p)" in weekly
    ):
        failures.append(
            f"expected 95% Gemini and 96% 3p: {before}{marker}{after}, {exc!r}"
        )


def _seed_agy_live_transcript(sid):
    from datetime import datetime, timezone

    real_dir = os.path.join(
        _HOME, ".gemini", "antigravity-cli", "brain", sid, ".system_generated", "logs"
    )
    os.makedirs(real_dir, exist_ok=True)
    real_transcript = os.path.join(real_dir, "transcript.jsonl")
    broken_transcript = os.path.join(
        _HOME,
        ".gemini",
        "antigravity",
        "brain",
        sid,
        ".system_generated",
        "logs",
        "transcript.jsonl",
    )
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    beacon_text = (
        '<progress-beacon>{"kind": "begin", "eta_seconds": 300,'
        ' "summary": "building agy qol"}</progress-beacon>'
    )
    entries = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "created_at": now_iso,
            "content": "hello agy",
        },
        {
            "step_index": 1,
            "source": "SYSTEM",
            "type": "USER_INPUT",
            "created_at": now_iso,
            "content": "ignored",
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "created_at": now_iso,
            "model": "gemini-4-carbon-high",
            "input_tokens": 4_000,
            "cache_read_tokens": 250_000,
            "output_tokens": 800,
            "content": beacon_text,
        },
    ]
    with open(real_transcript, "w", encoding=_TEXT_ENCODING) as handle:
        handle.write("123\n")
        for item in entries:
            handle.write(json.dumps(item) + "\n")
        handle.write('"PLANNER_RESPONSE"\n')
        handle.write("PLANNER_RESPONSE {not-json\n")
        handle.write(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 0}) + "\n")
        handle.write(json.dumps({"type": "GENERIC", "content": "trailing"}) + "\n")
    return real_transcript, broken_transcript


def _check_agy_transcript_helpers(failures, sid, real_transcript, broken_transcript):
    from statusline_lib.agy_transcript import (
        entry_timestamp_seconds,
        is_agy_user_prompt,
        read_tail_ctx_used,
        resolve_agy_transcript_path,
    )
    from statusline_lib.beacon_anchors import latest_beacon_payload_from_state

    if resolve_agy_transcript_path(real_transcript, "") != real_transcript:
        failures.append("resolve_agy_transcript_path missed existing path")
    if resolve_agy_transcript_path(broken_transcript, "") != real_transcript:
        failures.append("resolve_agy_transcript_path missed -cli repair")
    if resolve_agy_transcript_path(None, "") is not None:
        failures.append("resolve_agy_transcript_path(None, '') must be None")
    if resolve_agy_transcript_path("/no/such/path", "") is not None:
        failures.append("resolve_agy_transcript_path(/no/such/path) must be None")
    if read_tail_ctx_used(broken_transcript, sid, tail_bytes=512) != 254_000:
        failures.append("read_tail_ctx_used should read 254,000 across tail seek")
    if (
        read_tail_ctx_used(broken_transcript, sid, tail_bytes=32, max_bytes=32)
        is not None
    ):
        failures.append("read_tail_ctx_used with max_bytes=32 must return None")
    empty_tx = os.path.join(os.path.dirname(real_transcript), "zero-only.jsonl")
    with open(empty_tx, "w", encoding=_TEXT_ENCODING) as handle:
        handle.write('{"type": "PLANNER_RESPONSE", "input_tokens": 0}\n')
    if read_tail_ctx_used(empty_tx, "") is not None:
        failures.append("zero-token transcript reaching byte 0 must return None")
    with patch(
        "statusline_lib.agy_transcript.os.path.getsize", side_effect=OSError("x")
    ):
        if read_tail_ctx_used(real_transcript, sid) is not None:
            failures.append("read_tail_ctx_used must return None on OSError")
    if read_tail_ctx_used("/no/such/path", "missing-sid") is not None:
        failures.append("read_tail_ctx_used must return None when missing")
    if is_agy_user_prompt({"type": "OTHER"}) or is_agy_user_prompt(
        {"type": "USER_INPUT", "source": "SYSTEM", "content": "x"}
    ):
        failures.append("is_agy_user_prompt accepted non-user entry")
    if entry_timestamp_seconds({}) or entry_timestamp_seconds({"created_at": "bad"}):
        failures.append("entry_timestamp_seconds must return None on invalid input")
    if latest_beacon_payload_from_state(None) is not None:
        failures.append("latest_beacon_payload_from_state(None) must be None")
    bad_payload = latest_beacon_payload_from_state(
        {"latest_beacon": {"kind": "begin"}, "latest_ts": "bad"}
    )
    naive_payload = latest_beacon_payload_from_state(
        {"latest_beacon": {"kind": "begin"}, "latest_ts": "2026-01-01T00:00:00"},
        now_unix=1_900_000_000.0,
    )
    bad_age = None if bad_payload is None else bad_payload["age_seconds"]
    naive_age = None if naive_payload is None else naive_payload["age_seconds"]
    if (
        bad_payload is None
        or naive_payload is None
        or bad_age is not None
        or naive_age is None
    ):
        failures.append(f"latest_ts age handling wrong: {bad_age!r}, {naive_age!r}")
    _check_agy_beacon_and_pace_single_scan(failures, sid)


def _check_agy_beacon_and_pace_single_scan(failures, sid):
    from statusline_lib import beacon as beacon_mod
    from statusline_lib import pace as pace_mod
    from statusline_lib import transcript_summaries as summaries_mod
    from statusline_lib.beacon_anchors import _scan_beacon_anchors

    summaries_mod.reset_transcript_summaries()
    scans = []
    with (
        patch.object(
            summaries_mod,
            "_scan_beacon_anchors",
            side_effect=lambda p: scans.append(p) or _scan_beacon_anchors(p),
        ),
        patch.object(
            beacon_mod,
            "_beacons_latest_cached",
            side_effect=AssertionError("AGY beacon must not hit walker TTL cache"),
        ),
    ):
        for _ in range(3):
            rendered_beacon, _ = beacon_mod.format_beacon(sid)
            if not rendered_beacon or "building agy qol" not in rendered_beacon:
                failures.append(f"format_beacon missed AGY beacon: {rendered_beacon!r}")
    if len(scans) != 1:
        failures.append(f"expected 1 scan across 3 renders, got {len(scans)}")

    # Under the session's quota pool the seeded brain reaches agent-walker as a
    # projects root, even when no walker root resolves on its own.
    brain_root = os.path.realpath(
        os.path.join(_HOME, ".gemini", "antigravity-cli", "brain")
    )
    calls = []
    with (
        patch.object(pace_mod, "_walker_root_list", return_value=[]),
        patch.object(
            pace_mod,
            "_walker_subcommand",
            side_effect=lambda *args, **_: calls.append(args) or {"hourly": [1.5]},
        ),
    ):
        hourly = pace_mod._walk_pace_hourly(time.time() - 3600, "gemini")
    if hourly != [1.5] or not calls or calls[0][5:7] != ("--projects-root", brain_root):
        failures.append(f"AGY brain missed the pace-hourly roots: {calls!r}")


def _check_agy_transcript_walk_beacon_and_metadata(failures):
    from statusline_lib.transcript_summaries import reset_transcript_summaries

    sid = "agy-live-session-42"
    real_transcript, broken_transcript = _seed_agy_live_transcript(sid)
    reset_transcript_summaries()

    payload = _agy_payload(
        session_id=sid,
        conversation_id=sid,
        conversation_title="AGY Live Session",
        transcript_path=broken_transcript,
        model={
            "id": "Gemini 4 Carbon",
            "display_name": "Gemini 4 Carbon",
            "effort": "high",
        },
        cycle_mode="auto",
        tool_confirmation_pending=True,
        subagents=[{"name": "worker-1", "role": "Tests", "status": "running"}],
    )
    out, exc = _run_main(payload)
    if exc is not None:
        failures.append(f"full AGY render raised {exc!r}")
    for expected in (
        "gemini4-carbon",
        "(High)",
        "1 turn",
        "AGY Live Session",
        "[! confirm]",
        "[auto]",
        "building agy qol",
        "agents:",
        "Tests (running)",
    ):
        if expected not in out:
            failures.append(f"full AGY render missing {expected!r} in {out!r}")
    _check_agy_transcript_helpers(failures, sid, real_transcript, broken_transcript)


def _check_agy_explicit_zero_cost_vs_omitted(failures):
    walk = {**walk_transcript(""), "cost": 0.26, "subagent_cost": 0.11}
    omitted = render_claude_statusline(_agy_payload(), "", walk, 1_000.0)
    if "$0.26" not in omitted or "($0.11" not in omitted:
        failures.append(f"omitted AGY cost must fall back to walk, got {omitted!r}")
    zero_both = render_claude_statusline(
        _agy_payload(cost={"total_usd": 0, "subagent_usd": 0}), "", walk, 1_000.0
    )
    if "$0.26" in zero_both or "sub)" in zero_both:
        failures.append(
            f"explicit zero AGY cost/subagent must be honored: {zero_both!r}"
        )


def _check_agy_model_and_context(failures):
    folder = Path(_HOME) / ".gemini" / "antigravity-cli"
    folder.mkdir(parents=True, exist_ok=True)
    settings = folder / "settings.json"
    carbon = "Gemini 4 Carbon (High)"
    neon = "Orchestrator (Neon)"
    unknown = "Unrecognized model"
    transcript = folder / "switch.jsonl"
    transcript.write_text(
        '{"type":"USER_INPUT","content":"<USER_SETTINGS_CHANGE>\\n'
        "The user changed setting `Model Selection` from Gemini 4 Neon (High) "
        'to Gemini 4 Carbon (High). Next message."}\n'
        '{"type":"PLANNER_RESPONSE","model":"gemini-4-hydrogen-high","input_tokens":100}\n',
        encoding=_TEXT_ENCODING,
    )
    prior_switch = folder / "prior-switch.jsonl"
    prior_switch.write_text(
        '{"type":"USER_INPUT","content":"<USER_SETTINGS_CHANGE>\\n'
        "The user changed setting `Model Selection` from Claude Opus 5.5 "
        'to Orchestrator (Neon). Next message."}\n',
        encoding=_TEXT_ENCODING,
    )
    for planner, executor, model, path, badge, denominator in (
        (carbon, "", neon, "", "orchestrator-carbon", "1.05M (29.1%)"),
        (carbon, "", neon, prior_switch, "orchestrator-carbon", "1.05M (29.1%)"),
        (carbon, carbon, neon, "", "gemini4-carbon (High)", "1.05M (29.1%)"),
        ("Gemini 4 Neon", "", neon, transcript, "orchestrator-carbon", "1.05M (29.1%)"),
        ("", "", unknown, transcript, "gemini4-carbon (High)", "1.05M (29.1%)"),
        ("", "", unknown, "", unknown, "???"),
    ):
        settings.write_text(
            json.dumps(
                {
                    "model": neon,
                    "orchestrator": {"planner": planner, "executor": executor},
                }
            ),
            encoding=_TEXT_ENCODING,
        )
        payload = _agy_payload(
            model={"id": model},
            transcript_path=str(path),
            context_window={
                "context_window_size": 0,
                "current_usage": {"input_tokens": 305_000},
            },
        )
        with patch.dict(os.environ, STATUSLINE_PLATFORM="antigravity"):
            out, exc = _run_main(payload)
        plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
        if exc or badge not in plain or f"305.0K / {denominator}" not in plain:
            failures.append(
                f"expected {badge}, 305.0K / {denominator}: {plain!r}, {exc!r}"
            )


def check(failures):
    _check_claude_payload_broken_walk_renders_no_cache_field(failures)
    _check_agy_payload_renders_turn_marked_cache(failures)
    _check_agy_quota_never_hides_hottest_5h_window(failures)
    _check_agy_transcript_walk_beacon_and_metadata(failures)
    _check_agy_explicit_zero_cost_vs_omitted(failures)
    _check_agy_model_and_context(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Antigravity model, context, cache, and quota dispatch")


if __name__ == "__main__":
    main()

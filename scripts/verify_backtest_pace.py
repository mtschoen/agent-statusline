"""Verify the backtest harness reconstruction + scoring on a synthetic corpus.

Fakes the agent-walker pace-hourly call, then checks that reconstruct_window
builds the walker argv for the window, cuts the reply to whole window hours
(length matches the window, sum equals the total turn cost) and keeps a failed
walk (None) distinct from no-roots / zero-spend ([]); normalize_to_full turns the
cumulative curve into a 0..100 synthetic-util series ending at exactly 100; and
score_candidate runs project_delta across the window and returns finite
convergence / jumpiness / false-call metrics.

Run from anywhere; imports from `agent-statusline` by path.
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scripts.backtest_pace as bt
from statusline_lib.project import DEFAULT_PARAMS

_HOUR = 3600.0


class _FakeWalker:
    """Stands in for agent-walker pace-hourly: records each argv and answers
    with one $25 turn a minute into every 24th hour, at the bucket count the
    binary would report for the argv's --win-start and --now."""

    def __init__(self):
        self.calls = []

    def __call__(self, subcommand, *args, timeout=2):
        self.calls.append(((subcommand, *args), timeout))
        win_start = float(args[args.index("--win-start") + 1])
        now = float(args[args.index("--now") + 1])
        buckets = max(1, int((now - win_start) // 3600) + 1)
        return {"hourly": [25.0 if i % 24 == 0 else 0.0 for i in range(buckets)]}


def _check_reconstruct_and_score(failures):
    period = 7 * 24 * _HOUR
    win_start = 1_700_000_000.0
    win_end = win_start + period
    fake = _FakeWalker()
    saved = bt._walker_subcommand
    bt._walker_subcommand = fake
    try:
        hourly = bt.reconstruct_window(["root-a", "root-b"], win_start, win_end)
        no_roots = bt.reconstruct_window([], win_start, win_end)
        bt._walker_subcommand = lambda *_args, **_kwargs: None
        failed = bt.reconstruct_window(["root-a"], win_start, win_end)
    finally:
        bt._walker_subcommand = saved
    expected_argv = (
        "pace-hourly",
        "--win-start",
        repr(win_start),
        "--now",
        repr(win_end - 1.0),
        "--projects-root",
        "root-a",
        "--extra-projects-root",
        "root-b",
        "--no-config",
    )
    if fake.calls != [(expected_argv, bt._WALK_TIMEOUT_SECONDS)]:
        failures.append(f"walker calls: {fake.calls!r}")
    if no_roots != [] or failed is not None:
        failures.append(f"no roots / failed walk: {no_roots!r} / {failed!r}")
    if hourly is None:
        failures.append("reconstruct_window returned None on positive control")
        return
    if len(hourly) != int(period // 3600):
        failures.append(
            f"hourly length {len(hourly)} != {int(period // 3600)} window hours"
        )
    if abs(sum(hourly) - 175.0) > 1e-6:
        failures.append(f"window total should be $175.00, got ${sum(hourly):.2f}")

    util_series = bt.normalize_to_full(hourly)
    if not util_series or abs(util_series[-1] - 100.0) > 1e-6:
        failures.append(
            f"normalized util should end at 100, got {util_series[-1] if util_series else 'EMPTY'}"
        )
    if any(b - a < -1e-9 for a, b in zip(util_series, util_series[1:])):
        failures.append("normalized util must be monotonically non-decreasing")

    metrics = bt.score_candidate(hourly, util_series, period, DEFAULT_PARAMS)
    if metrics is None:
        failures.append("positive control should have replay observations")
        return
    for key in ("convergence_mae_h", "jumpiness_h", "false_calls"):
        if key not in metrics or not math.isfinite(metrics[key]):
            failures.append(f"score_candidate missing/non-finite metric: {key}")


def _check_window_segmentation(failures):
    # Four weekly resets => three candidate windows; exclude drops the middle one.
    period = 7 * 24 * _HOUR
    r0 = 1_700_000_000.0
    resets = [r0, r0 + period, r0 + 2 * period, r0 + 3 * period]
    windows = list(
        bt.iter_windows(
            resets, period_seconds=period, exclude=(r0 + period, r0 + 2 * period)
        )
    )
    starts = [w[0] for w in windows]
    if (r0 + period) in starts:
        failures.append(
            "excluded window (start inside exclude range) should not be yielded"
        )
    for start, end in windows:
        if abs((end - start) - period) > 1e-6:
            failures.append(f"window {start}->{end} should span exactly one period")
    if not windows:
        failures.append("should still yield the non-excluded windows")


def _check_cli_rejections(failures):
    import contextlib
    import io
    from unittest.mock import patch

    r0 = "2026-01-01T00:00:00Z"
    r1 = "2026-01-01T03:00:00Z"
    r2 = "2026-01-01T06:00:00Z"
    for days, resets, replies, expected, diagnostic_stream in (
        (0.125, [r0, r1, r2], [{"hourly": [25, 0, 25]}, None], r1, "stderr"),
        (0.125, [r0, r1], [{"hourly": [0, 0, 0]}], "no windows with spend", "stdout"),
        # A nominal one-hour period still selects this 30-minute reset pair.
        (
            1 / 24,
            [r0, "2026-01-01T00:30:00Z"],
            [{"hourly": [0.6]}],
            "at least one hour",
            "stderr",
        ),
        # A one-hour period has no pre-reset hourly sample, so nothing is scored.
        (
            1 / 24,
            [r0, "2026-01-01T01:00:00Z"],
            [{"hourly": [25.0]}],
            "no windows with spend and a pre-reset observation",
            "stdout",
        ),
        # Samples without a usable projection are not observations.
        (
            0.125,
            [r0, r1],
            [{"hourly": [0, 0, 25]}],
            "no windows with spend and a pre-reset observation",
            "stdout",
        ),
        # A sample at the supplied reset is outside the replay even when the
        # nominal period is longer than the actual reset interval.
        (
            0.052083333333333336,
            [r0, "2026-01-01T01:00:00Z"],
            [{"hourly": [25.0]}],
            "no windows with spend and a pre-reset observation",
            "stdout",
        ),
    ):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(bt, "_walker_root_list", return_value=["root-a"]),
            patch.object(bt, "_walker_subcommand", side_effect=replies),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = bt.main(["--period-days", str(days), "--resets", ",".join(resets)])
        diagnostic = stderr if diagnostic_stream == "stderr" else stdout
        if (
            code == 0
            or expected not in diagnostic.getvalue()
            or "recommended default:" in stdout.getvalue() + stderr.getvalue()
        ):
            failures.append(
                f"unexpected result for {resets}: {code}, {stdout.getvalue()!r}, {stderr.getvalue()!r}"
            )
        if (
            days == 1 / 24
            and "01:00:00Z" in resets[-1]
            and "skipped 1" not in stdout.getvalue()
        ):
            failures.append(
                f"one-hour window should be skipped once: {stdout.getvalue()!r}"
            )


def _check_scored_positive_control(failures):
    import contextlib
    import io
    from unittest.mock import patch

    stdout = io.StringIO()
    with (
        patch.object(bt, "_walker_root_list", return_value=["root-a"]),
        patch.object(bt, "_walker_subcommand", return_value={"hourly": [25, 0, 25]}),
        contextlib.redirect_stdout(stdout),
    ):
        code = bt.main(
            [
                "--period-days",
                "0.125",
                "--resets",
                "2026-01-01T00:00:00Z,2026-01-01T03:00:00Z",
            ]
        )
    if code != 0 or "recommended default:" not in stdout.getvalue():
        failures.append(f"3h period should score and recommend: {code}")


def check(failures):
    _check_scored_positive_control(failures)
    _check_reconstruct_and_score(failures)
    _check_window_segmentation(failures)
    _check_cli_rejections(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: backtest reconstruct + normalize + score produce sane, finite metrics")


if __name__ == "__main__":
    main()

"""Verify statusline_lib/utilization_log.py: the throttled, append-only log of
raw quota utilization samples. Every clock is injected (`now` is a parameter),
and the log directory is a temporary directory, so nothing reads real time or
touches the real app directory.

Run from anywhere; imports from agent-statusline by path.
"""

import json
import os
import stat
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import statusline_lib.utilization_log as utilization_log
from statusline_lib import server_jobs
from statusline_lib.utilization_log import (
    capture_utilization_samples,
    log_utilization_samples,
    refresh_utilization_log,
)

_TEXT_ENCODING = "utf-8"
# Bounds a hang if an event never fires; no check asserts on elapsed time.
_HANG_GUARD_SECONDS = 2.0
_HOUR = 3600
_BASE = 1_700_000_400  # a fixed instant, 400s into an hour bucket
_RESET_FIVE_HOUR = _BASE + 4 * _HOUR
_RESET_WEEKLY = _BASE + 5 * 86400


def _limits(five=12.5, weekly=30, five_reset=_RESET_FIVE_HOUR):
    return {
        "five_hour": {"used_percentage": five, "resets_at": five_reset},
        "seven_day": {"used_percentage": weekly, "resets_at": _RESET_WEEKLY},
    }


def _samples(directory):
    path = os.path.join(directory, utilization_log.LOG_FILE_NAME)
    if not os.path.exists(path):
        return []
    with open(path, encoding=_TEXT_ENCODING) as f:
        return [json.loads(line) for line in f if line.strip()]


def _isolated_prefs(directory, contents=None):
    """Point the prefs file at the temp directory (absent unless `contents`)."""
    path = os.path.join(directory, "prefs.json")
    if contents is not None:
        with open(path, "w", encoding=_TEXT_ENCODING) as f:
            json.dump(contents, f)
    return patch.dict(
        os.environ, {"STATUSLINE_PREFS_PATH": path, "STATUSLINE_UTILIZATION_LOG": ""}
    )


def check_first_sample_is_written(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        with patch.object(utilization_log, "hostname", lambda: "testhost"):
            log_utilization_samples(_limits(), _BASE, directory)
        samples = {s["window"]: s for s in _samples(directory)}
        if set(samples) != {"five_hour", "seven_day"}:
            failures.append(f"both windows must be logged: {sorted(samples)}")
            return
        five = samples["five_hour"]
        expected = {
            "sampled_at_unix": _BASE,
            "sampled_at": "2023-11-14T22:20:00+00:00",
            "host": "testhost",
            "window": "five_hour",
            "used_percentage": 12.5,
            "resets_at": _RESET_FIVE_HOUR,
        }
        if five != expected:
            failures.append(f"sample fields wrong: {five!r}")
        if os.name == "posix":
            log_path = os.path.join(directory, utilization_log.LOG_FILE_NAME)
            mode = stat.S_IMODE(os.stat(log_path).st_mode)
            if mode != 0o600:
                failures.append(f"the sample log must be owner-only: {mode:o}")


def check_same_hour_is_suppressed_and_next_hour_written(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        log_utilization_samples(_limits(), _BASE, directory)
        log_utilization_samples(_limits(five=13), _BASE + 600, directory)
        if len(_samples(directory)) != 2:
            failures.append("a second sample inside the same hour must be suppressed")
        log_utilization_samples(_limits(five=14), _BASE + _HOUR, directory)
        samples = _samples(directory)
        if len(samples) != 4:
            failures.append(f"the next hour must write both windows: {len(samples)}")
        elif samples[-2]["used_percentage"] != 14:
            failures.append("the next hour's sample must carry the new reading")


def check_reset_change_forces_a_write(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        log_utilization_samples(_limits(), _BASE, directory)
        log_utilization_samples(
            _limits(five=1, five_reset=_RESET_FIVE_HOUR + 5 * _HOUR),
            _BASE + 60,
            directory,
        )
        samples = _samples(directory)
        windows = [s["window"] for s in samples]
        if windows != ["five_hour", "seven_day", "five_hour"]:
            failures.append(
                f"only the reset window may be re-sampled in-hour: {windows}"
            )


def check_windows_are_independent_and_extras_are_logged(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        log_utilization_samples(
            {"five_hour": {"used_percentage": 5, "resets_at": 1}}, _BASE, directory
        )
        limits = {
            "five_hour": {"used_percentage": 5, "resets_at": 1},
            "seven_day_opus": {"used_percentage": 7, "resets_at": 2},
        }
        log_utilization_samples(limits, _BASE + 10, directory)
        windows = [s["window"] for s in _samples(directory)]
        if windows != ["five_hour", "seven_day_opus"]:
            failures.append(f"windows must throttle independently: {windows}")


def check_preference_off_writes_nothing(failures):
    with (
        tempfile.TemporaryDirectory() as directory,
        _isolated_prefs(directory, {"STATUSLINE_UTILIZATION_LOG": "0"}),
    ):
        log_utilization_samples(_limits(), _BASE, directory)
        if os.listdir(directory) != ["prefs.json"]:
            failures.append(
                f"preference off must write nothing: {os.listdir(directory)}"
            )


def check_unwritable_location_does_not_raise(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        blocker = os.path.join(directory, "blocker")
        with open(blocker, "w", encoding=_TEXT_ENCODING) as f:
            f.write("a file where a directory is expected")
        try:
            log_utilization_samples(_limits(), _BASE, os.path.join(blocker, "inner"))
        except Exception as error:
            failures.append(f"an unwritable location must not raise: {error!r}")


def check_malformed_data_writes_nothing(failures):
    malformed = (
        None,
        "text",
        [],
        {},
        {"five_hour": "oops"},
        {"five_hour": {}},
        {"five_hour": {"used_percentage": None}},
        {"five_hour": {"used_percentage": "12"}},
        {"five_hour": {"used_percentage": True}},
    )
    for rate_limits in malformed:
        with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
            try:
                log_utilization_samples(rate_limits, _BASE, directory)
            except Exception as error:
                failures.append(f"{rate_limits!r} must not raise: {error!r}")
            if _samples(directory):
                failures.append(f"{rate_limits!r} must write nothing")


def check_missing_reset_time_is_logged_as_null(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        log_utilization_samples({"five_hour": {"used_percentage": 3}}, _BASE, directory)
        samples = _samples(directory)
        if len(samples) != 1 or samples[0]["resets_at"] is not None:
            failures.append(f"a missing resets_at must log as null: {samples}")


def check_short_write_is_reported_and_retried(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        real_write = os.write

        def short_write(descriptor, data):
            return real_write(descriptor, data[:100])

        with patch.object(utilization_log.os, "write", short_write):
            log_utilization_samples(_limits(), _BASE, directory)
        state_path = os.path.join(directory, utilization_log.STATE_FILE_NAME)
        if os.path.exists(state_path):
            failures.append("a short write must not advance throttle state")
        error_path = os.path.join(directory, utilization_log.ERROR_LOG_FILE_NAME)
        error = ""
        if os.path.exists(error_path):
            with open(error_path, encoding=_TEXT_ENCODING) as f:
                error = f.read()
        if "incomplete append" not in error:
            failures.append(f"a short write must be reported: {error!r}")

        retry_time = _BASE + 60
        log_utilization_samples(_limits(five=13.5, weekly=31), retry_time, directory)
        log_path = os.path.join(directory, utilization_log.LOG_FILE_NAME)
        recovered = []
        malformed = 0
        with open(log_path, encoding=_TEXT_ENCODING) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    sample = json.loads(line)
                except json.JSONDecodeError:
                    malformed += 1
                    continue
                recovered.append(
                    (
                        sample["window"],
                        sample["sampled_at_unix"],
                        sample["used_percentage"],
                    )
                )
        expected = [("five_hour", retry_time, 13.5), ("seven_day", retry_time, 31)]
        if recovered != expected or malformed != 1:
            failures.append(
                "a retry must leave independent records around one malformed "
                f"line: {recovered}, malformed={malformed}"
            )


def check_default_directory_is_the_app_directory(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        with patch.object(utilization_log, "app_dir", lambda: directory):
            log_utilization_samples(_limits(), _BASE)
        if len(_samples(directory)) != 2:
            failures.append("the default location must be app_dir()")


def check_capture_without_a_pool_logs_inline(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        previous = server_jobs.set_refresh_sink(None)
        try:
            capture_utilization_samples(_limits(), _BASE, directory)
        finally:
            server_jobs.set_refresh_sink(previous)
        if len(_samples(directory)) != 2:
            failures.append("with no pool, capture must log on the calling thread")


def check_capture_with_a_pool_defers_and_coalesces(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        requests = []
        previous = server_jobs.set_refresh_sink(
            lambda kind, argument: requests.append((kind, argument)) or True
        )
        try:
            capture_utilization_samples(_limits(five=1), _BASE, directory)
            capture_utilization_samples(_limits(five=2), _BASE + 60, directory)
            for unusable in (None, {}, {"five_hour": {"used_percentage": None}}):
                capture_utilization_samples(unusable, _BASE + 120, directory)
        finally:
            server_jobs.set_refresh_sink(previous)
        if _samples(directory):
            failures.append("with a pool, capture must not write on the caller")
        if [kind for kind, _ in requests] != ["utilization-log"]:
            failures.append(f"capture must request the pool job: {requests}")
        refresh_utilization_log("")
        samples = _samples(directory)
        if [(s["window"], s["used_percentage"]) for s in samples] != [
            ("five_hour", 2),
            ("seven_day", 30),
        ]:
            failures.append(f"only the newest pending snapshot may land: {samples}")
        elif samples[0]["sampled_at_unix"] != _BASE + 60:
            failures.append("the pending snapshot must keep its render timestamp")
        refresh_utilization_log("")
        if len(_samples(directory)) != 2:
            failures.append("an empty pending slot must log nothing")


def check_a_snapshot_after_the_last_slot_read_is_not_stranded(failures):
    """The runner blocks after the real job has seen an empty slot but before
    the pool releases its claim: the window where a refused submit used to
    leave the next snapshot parked forever."""
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        drained = threading.Event()
        proceed = threading.Event()
        runs = []

        def gated_runner(kind, argument):
            server_jobs.run_refresh(kind, argument)
            runs.append(kind)
            if len(runs) == 1:
                drained.set()
                proceed.wait(_HANG_GUARD_SECONDS)

        pool = server_jobs.WorkerPool(size=1, runner=gated_runner)
        previous = server_jobs.set_refresh_sink(pool.submit)
        pool.start()
        try:
            capture_utilization_samples(_limits(), _BASE, directory)
            if not drained.wait(_HANG_GUARD_SECONDS):
                failures.append("the first capture must reach the worker")
            capture_utilization_samples(_limits(five=20), _BASE + _HOUR, directory)
        finally:
            proceed.set()
            pool.stop()
            server_jobs.set_refresh_sink(previous)
        stamps = [(s["window"], s["sampled_at_unix"]) for s in _samples(directory)]
        expected = [
            ("five_hour", _BASE),
            ("seven_day", _BASE),
            ("five_hour", _BASE + _HOUR),
            ("seven_day", _BASE + _HOUR),
        ]
        if stamps != expected:
            failures.append(f"a late snapshot must not be stranded: {stamps}")


def check_a_refused_or_failed_job_does_not_wedge_capture(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        accepted = []
        previous = server_jobs.set_refresh_sink(lambda kind, argument: False)
        try:
            capture_utilization_samples(_limits(), _BASE, directory)
            server_jobs.set_refresh_sink(
                lambda kind, argument: accepted.append(kind) or True
            )
            capture_utilization_samples(_limits(), _BASE + 5, directory)
        finally:
            server_jobs.set_refresh_sink(previous)
        if accepted != ["utilization-log"]:
            failures.append(
                f"a refused submit must leave capture able to retry: {accepted}"
            )

        def failing(*arguments):
            raise KeyboardInterrupt

        with patch.object(utilization_log, "log_utilization_samples", failing):
            try:
                refresh_utilization_log("")
            except KeyboardInterrupt:
                accepted.append("job-raised")
        accepted.remove("job-raised")
        server_jobs.set_refresh_sink(
            lambda kind, argument: accepted.append(kind) or True
        )
        try:
            capture_utilization_samples(_limits(), _BASE + 9, directory)
        finally:
            server_jobs.set_refresh_sink(previous)
        if accepted != ["utilization-log"] * 2:
            failures.append(f"a failed job must release the active flag: {accepted}")
        refresh_utilization_log("")

        def raising(kind, argument):
            raise RuntimeError("sink failed before enqueue")

        server_jobs.set_refresh_sink(raising)
        try:
            capture_utilization_samples(_limits(), _BASE + 20, directory)
            server_jobs.set_refresh_sink(
                lambda kind, argument: accepted.append(kind) or True
            )
            capture_utilization_samples(_limits(), _BASE + 21, directory)
        finally:
            server_jobs.set_refresh_sink(previous)
        if accepted != ["utilization-log"] * 3:
            failures.append(f"a raising submit must release the flag: {accepted}")
        refresh_utilization_log("")


def _reject_constant(name):
    raise ValueError(f"non-JSON constant {name}")


def _strict_lines(directory):
    path = os.path.join(directory, utilization_log.LOG_FILE_NAME)
    if not os.path.exists(path):
        return []
    with open(path, encoding=_TEXT_ENCODING) as f:
        return [
            json.loads(line, parse_constant=_reject_constant)
            for line in f
            if line.strip()
        ]


def check_non_finite_readings_do_not_consume_the_hour(failures):
    for bad in (float("inf"), float("-inf"), float("nan")):
        with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
            first = {
                "five_hour": {"used_percentage": bad, "resets_at": 7},
                "seven_day": {"used_percentage": 30, "resets_at": 8},
            }
            log_utilization_samples(first, _BASE, directory)
            retry = {"five_hour": {"used_percentage": 22, "resets_at": 7}}
            log_utilization_samples(retry, _BASE + 60, directory)
            try:
                rows = [
                    (r["window"], r["sampled_at_unix"], r["used_percentage"])
                    for r in _strict_lines(directory)
                ]
            except ValueError as error:
                failures.append(f"{bad!r} must not write non-JSON: {error}")
                continue
            expected = [("seven_day", _BASE, 30), ("five_hour", _BASE + 60, 22)]
            if rows != expected:
                failures.append(f"{bad!r} must leave the hour due: {rows}")


def check_unencodable_reset_metadata_is_recorded_as_null(failures):
    unusable = (
        float("inf"),
        float("nan"),
        [float("nan")],
        {"at": float("inf")},
        True,
    )
    for reset in unusable:
        with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
            limits = {
                "five_hour": {"used_percentage": 4, "resets_at": reset},
                "seven_day": {"used_percentage": 9, "resets_at": 8},
            }
            log_utilization_samples(limits, _BASE, directory)
            log_utilization_samples(limits, _BASE + 60, directory)
            try:
                rows = [
                    (r["window"], r["used_percentage"], r["resets_at"])
                    for r in _strict_lines(directory)
                ]
            except ValueError as error:
                failures.append(f"reset {reset!r} must not write non-JSON: {error}")
                continue
            if rows != [("five_hour", 4, None), ("seven_day", 9, 8)]:
                failures.append(f"reset {reset!r} must log null once: {rows}")
            with open(
                os.path.join(directory, utilization_log.STATE_FILE_NAME),
                encoding=_TEXT_ENCODING,
            ) as f:
                try:
                    json.loads(f.read(), parse_constant=_reject_constant)
                except ValueError as error:
                    failures.append(f"reset {reset!r} must keep state strict: {error}")


def check_a_non_finite_encode_does_not_advance_throttle(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        with patch.object(utilization_log, "hostname", lambda: float("nan")):
            log_utilization_samples(_limits(), _BASE, directory)
        if os.path.exists(os.path.join(directory, utilization_log.STATE_FILE_NAME)):
            failures.append("a failed encode must not advance throttle state")
        if _samples(directory):
            failures.append("a failed encode must not append")
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        windows = {"five_hour": {"hour": 1, "resets_at": float("nan")}}
        try:
            utilization_log._write_state(os.path.join(directory, "state"), windows)
        except ValueError:
            return
        failures.append("the state file must reject non-finite values")


def check_huge_integer_reading_is_logged_and_never_raises(failures):
    huge = 10**400
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        limits = {"extra": {"used_percentage": huge, "resets_at": huge}, **_limits()}
        try:
            log_utilization_samples(limits, _BASE, directory)
            capture_utilization_samples(limits, _BASE + 60, directory)
        except Exception as error:
            failures.append(f"a huge integer must not raise: {error!r}")
            return
        rows = [(r["window"], r["used_percentage"]) for r in _strict_lines(directory)]
        expected = [("extra", huge), ("five_hour", 12.5), ("seven_day", 30)]
        if rows != expected:
            failures.append(f"a huge integer must be logged as an integer: {rows}")


def check_capture_never_raises_on_the_render_loop(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        previous = server_jobs.set_refresh_sink(lambda kind, argument: True)
        try:
            with patch.object(
                utilization_log, "_sampleable_windows", side_effect=RuntimeError("x")
            ):
                capture_utilization_samples(_limits(), _BASE, directory)
        except Exception as error:
            failures.append(f"capture must not raise: {error!r}")
        finally:
            server_jobs.set_refresh_sink(previous)
        error_path = os.path.join(directory, utilization_log.ERROR_LOG_FILE_NAME)
        if not os.path.exists(error_path):
            failures.append("a capture failure must reach the error log")


def check_one_bad_window_does_not_abort_its_siblings(failures):
    with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
        real = utilization_log._sample_line

        def flaky(window, window_data, now, host):
            if window == "five_hour":
                raise RuntimeError("bad window")
            return real(window, window_data, now, host)

        with patch.object(utilization_log, "_sample_line", flaky):
            log_utilization_samples(_limits(), _BASE, directory)
        windows = [r["window"] for r in _strict_lines(directory)]
        if windows != ["seven_day"]:
            failures.append(f"siblings of a bad window must still land: {windows}")
        log_utilization_samples(_limits(), _BASE + 60, directory)
        windows = [r["window"] for r in _strict_lines(directory)]
        if windows != ["seven_day", "five_hour"]:
            failures.append(f"the failed window must stay due: {windows}")


def check_invalid_throttle_state_is_discarded_on_read(failures):
    """Each row seeds a state file, then renders twice in the same hour. The
    first render must append both windows once, the second must be
    suppressed, and the state must be rewritten as strict JSON holding exactly
    the two validated fields per window (plus any valid absent window)."""
    kept = {"hour": _BASE // _HOUR, "resets_at": 1}
    cases = (
        ("not json", "not json", ()),
        ("wrong root type", '{"windows": 5}', ()),
        ("non-dict entry", '{"windows": {"five_hour": 3}}', ()),
        (
            "infinity token",
            '{"windows": {"old": {"hour": 1, "resets_at": Infinity}}}',
            (),
        ),
        ("nan token", '{"windows": {"old": {"hour": NaN, "resets_at": 1}}}', ()),
        ("overflow float", '{"windows": {"old": {"hour": 1, "resets_at": 1e999}}}', ()),
        ("bool hour", '{"windows": {"old": {"hour": true, "resets_at": 1}}}', ()),
        ("list reset", '{"windows": {"old": {"hour": 1, "resets_at": [1]}}}', ()),
        (
            "legacy field with overflow",
            '{"windows": {"old": {"hour": 1, "resets_at": 7, '
            '"legacy": {"value": 1e999}}}}',
            ("old",),
        ),
        ("deep nesting", "[" * 100000, ()),
        ("valid absent window", json.dumps({"windows": {"kept": kept}}), ("kept",)),
    )
    for label, text, surviving in cases:
        with tempfile.TemporaryDirectory() as directory, _isolated_prefs(directory):
            state_path = os.path.join(directory, utilization_log.STATE_FILE_NAME)
            with open(state_path, "w", encoding=_TEXT_ENCODING) as f:
                f.write(text)
            log_utilization_samples(_limits(), _BASE, directory)
            log_utilization_samples(_limits(), _BASE + 60, directory)
            try:
                rows = [r["window"] for r in _strict_lines(directory)]
                with open(state_path, encoding=_TEXT_ENCODING) as f:
                    state = json.loads(f.read(), parse_constant=_reject_constant)
            except (ValueError, RecursionError) as error:
                failures.append(f"{label}: state or log not strict JSON: {error}")
                continue
            if rows != ["five_hour", "seven_day"]:
                failures.append(
                    f"{label}: first call appends once, second is suppressed: {rows}"
                )
            windows = state.get("windows", {})
            if sorted(windows) != sorted(("five_hour", "seven_day", *surviving)):
                failures.append(f"{label}: repaired state has wrong windows: {windows}")
            for name, entry in windows.items():
                if sorted(entry) != ["hour", "resets_at"]:
                    failures.append(f"{label}: {name} must hold only two fields")


def main():
    failures = []
    for check in (
        check_first_sample_is_written,
        check_same_hour_is_suppressed_and_next_hour_written,
        check_reset_change_forces_a_write,
        check_windows_are_independent_and_extras_are_logged,
        check_preference_off_writes_nothing,
        check_unwritable_location_does_not_raise,
        check_malformed_data_writes_nothing,
        check_missing_reset_time_is_logged_as_null,
        check_short_write_is_reported_and_retried,
        check_default_directory_is_the_app_directory,
        check_capture_without_a_pool_logs_inline,
        check_capture_with_a_pool_defers_and_coalesces,
        check_a_snapshot_after_the_last_slot_read_is_not_stranded,
        check_a_refused_or_failed_job_does_not_wedge_capture,
        check_non_finite_readings_do_not_consume_the_hour,
        check_huge_integer_reading_is_logged_and_never_raises,
        check_capture_never_raises_on_the_render_loop,
        check_one_bad_window_does_not_abort_its_siblings,
        check_invalid_throttle_state_is_discarded_on_read,
        check_unencodable_reset_metadata_is_recorded_as_null,
        check_a_non_finite_encode_does_not_advance_throttle,
    ):
        check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: utilization sample log throttle, preference and failure isolation")


if __name__ == "__main__":
    main()

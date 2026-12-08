"""Verify degraded concurrency outcomes without launching any clients.

scripts/verify_server_concurrency.py counts processes to assert the incident's
headline symptom cannot recur: no orphan interpreters, and never a second
server. Both counts go through psutil, and on a machine without it both
degrade to nothing. The orphan check then compares 0 against 0 and the
duplicate-server check sees only this process, so neither can fail. That is
the brief's design, but a run in that state must say so out loud: a bare
`OK:` line in a CI log would otherwise imply an assertion nobody made.

So this file pins both arms. One check forces the seam to None and requires
the skip to be reported; the other hands it a stand-in psutil showing a second
server and requires the counters to see it and the report to stay silent about
skipping. Both arms therefore run on every machine, whatever is installed:
the one with psutil still covers the absent path, and the one without still
covers the present path.

Nothing here starts, inspects or waits on a real process, and no check reads
a clock. The stand-in is a fixed list of (pid, command line) pairs.

Split out of scripts/verify_server_concurrency.py rather than appended to it
so these in-process checks stay separate from the live client-burst suite
without growing that module further against the aislop file-size check.

Run from anywhere; imports from agent-statusline by path.
"""

import contextlib
import io
import os
import subprocess
import sys
import types
from unittest.mock import Mock, patch

# The scripts directory, so the script under test is importable. Importing it
# is also what installs the isolated HOME and CLAUDE_STATE_DIR the whole server
# family runs under, so it has to happen before statusline_lib is touched.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import verify_server_concurrency as suite

# A pid the stand-in reports for its second server. Negative, so it can never
# collide with this process's own pid and can never name anything real.
_SECOND_SERVER_PID = -1


class _FakePsutil:
    """The two psutil entry points the counters use, over a fixed list of
    (pid, argument list) pairs.

    The argument list is a list of strings, the shape real psutil reports and
    the shape the counters join; a bare string would join character by
    character and silently match nothing. Every process in the list is
    reported alive, which is what a list psutil just enumerated means. No
    process is started, inspected or waited on, so both counters are a pure
    function of this list.
    """

    def __init__(self, processes):
        self.processes = [
            types.SimpleNamespace(
                info={"pid": pid, "name": "python.exe", "cmdline": list(arguments)}
            )
            for pid, arguments in processes
        ]

    def process_iter(self, attributes, ad_value=None):
        del attributes, ad_value
        return self.processes

    def pid_exists(self, pid):
        del pid
        return True


@contextlib.contextmanager
def _psutil_as(module):
    """Force what the script's _psutil() returns for the duration of the
    block, restoring the real resolution on the way out."""
    saved = suite._psutil_override
    suite._psutil_override = module
    try:
        yield
    finally:
        suite._psutil_override = saved


class _StateOnlyContext:
    """The one field _count_server_processes reads. No server runs here: these
    checks are about what the counters say, not about serving a render."""

    state_directory = suite._STATE_DIR


def _second_server_stand_in():
    """A psutil stand-in showing this process plus one second server started
    out of this checkout, which is exactly the shape the incident produced."""
    entry_point = os.path.join(suite._REPO, suite._SERVER_ENTRY_POINT)
    return _FakePsutil(
        [
            (os.getpid(), [sys.executable, os.path.abspath(__file__)]),
            (_SECOND_SERVER_PID, [sys.executable, entry_point]),
        ]
    )


def _reported(failures):
    """The lines _report prints for `failures`, captured rather than printed,
    with the exit code it returned."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = suite._report(failures)
    return buffer.getvalue().splitlines(), code


def check_the_absent_arm_reports_a_skip(failures):
    """Without psutil both counters are blind, so the run has to name the two
    assertions it did not really make."""
    with _psutil_as(None):
        orphans = suite._count_repository_python_processes()
        servers = suite._count_server_processes(_StateOnlyContext())
        lines, code = _reported([])
    if orphans != 0:
        failures.append(f"the orphan counter saw {orphans} without psutil, expected 0")
    if servers != 1:
        failures.append(
            f"the server counter saw {servers} without psutil; with no process"
            " scan it can only ever see this process, so it must report 1"
        )
    if suite._SKIP_LINE not in lines:
        failures.append(f"a psutil-less run must print the skip line: {lines}")
    if not lines or not lines[-1].endswith(suite._SKIPPED_SUFFIX):
        failures.append(f"a psutil-less run's OK line must name the gap: {lines}")
    if code != 0:
        failures.append(f"a psutil-less run with no failures must exit 0, got {code}")


def check_the_present_arm_counts_a_second_server(failures):
    """With psutil the counters have to see the thing the incident produced:
    a second server out of this checkout, and the interpreters running it."""
    with _psutil_as(_second_server_stand_in()):
        orphans = suite._count_repository_python_processes()
        servers = suite._count_server_processes(_StateOnlyContext())
        lines, code = _reported([])
    if orphans != 2:
        failures.append(f"the orphan counter saw {orphans} interpreters, expected 2")
    if servers != 2:
        failures.append(
            f"the server counter saw {servers} servers, expected 2;"
            " a duplicate server is the assertion the burst check rests on"
        )
    if lines != [suite._OK_LINE]:
        failures.append(f"a run with psutil must print a bare OK line: {lines}")
    if code != 0:
        failures.append(f"a passing run must exit 0, got {code}")


def check_a_failure_is_reported_whichever_arm_is_live(failures):
    """A skip is not an excuse: a real failure still prints and still exits
    non-zero, with or without psutil."""
    for module, name in ((None, "without psutil"), (_second_server_stand_in(), "with")):
        with _psutil_as(module):
            lines, code = _reported(["a deliberate failure"])
        if lines != ["FAIL: a deliberate failure"]:
            failures.append(f"{name}, a failing run printed {lines}")
        if code != 1:
            failures.append(f"{name}, a failing run exited {code}, expected 1")


def _simulate_burst(burst_results, probe_reply, submissions=None):
    cwds = ["cwd-0", "cwd-1", "cwd-2", "cwd-3"]
    pool = Mock()
    pool.peak_in_flight.return_value = 4
    pool.worker_count.return_value = 4
    recorded_submissions = submissions or [
        ("git-ref", cwd, accepted) for cwd in cwds for accepted in (True, False)
    ]
    pool.submissions.side_effect = lambda: list(recorded_submissions)
    context = types.SimpleNamespace(pool=pool, cwds=cwds)
    release = Mock()
    probe_before_release = []

    @contextlib.contextmanager
    def running_server(failures, runner):
        runner("git-ref", "cwd-0")
        yield context

    def request_render(kind, payload, info):
        probe_before_release.append(not release.set.called)
        recorded_submissions.append(("git-ref", "cwd-0", False))
        return probe_reply, False

    with (
        patch.multiple(
            suite,
            _running_server=running_server,
            _run_clients_in_parallel=Mock(return_value=burst_results),
            _expected_fallbacks=lambda context, count, cwd_count: ["fallback"] * count,
            _wedged=lambda entered, count: True,
            _count_server_processes=lambda context: 1,
        ),
        patch.multiple(
            suite.statusline_client,
            read_server_info=Mock(return_value={"port": 1}),
            request_render=request_render,
        ),
        patch.object(suite.threading, "Event", return_value=release),
    ):
        failures = []
        suite.check_fifty_concurrent_renders_leave_one_server(failures)
    if (
        release.wait.call_count != 1
        or release.wait.call_args.args
        or release.wait.call_args.kwargs
    ):
        failures.append("the refresher must wait for release without a timeout")
    if probe_before_release != [True]:
        failures.append("the probe must run exactly once before worker release")
    return failures


def check_burst_contention_requires_a_healthy_server(failures):
    """An all-fallback burst needs a datagram reply, not cached client output."""
    fallback = subprocess.CompletedProcess(["client"], 0, stdout="fallback")
    corrupt = subprocess.CompletedProcess(["client"], 0, stdout="corrupt")
    cases = (
        ("all fall back, server recovers (issue 203)", fallback, "concurre opus", None),
        (
            "no datagram despite a fresh cached fallback",
            fallback,
            None,
            "no renders received a server reply",
        ),
        (
            "malformed datagram reply",
            fallback,
            "corrupt",
            "no renders received a server reply",
        ),
        (
            "corrupt burst output",
            corrupt,
            "concurre opus",
            "produced unexpected output",
        ),
    )
    for name, last_result, probe_reply, expected in cases:
        results = _simulate_burst([fallback] * 49 + [last_result], probe_reply)
        if expected is None and results:
            failures.append(f"{name}: unexpected failures {results}")
        elif expected is not None and not any(expected in result for result in results):
            failures.append(f"{name}: expected {expected!r}, got {results}")


def check_the_probe_cannot_supply_burst_telemetry(failures):
    """A refusal submitted by the probe cannot repair a missing burst refusal."""
    fallback = subprocess.CompletedProcess(["client"], 0, stdout="fallback")
    submissions = [
        ("git-ref", cwd, accepted)
        for cwd in ("cwd-0", "cwd-1", "cwd-2", "cwd-3")
        for accepted in ((True,) if cwd == "cwd-0" else (True, False))
    ]
    results = _simulate_burst([fallback] * 50, "concurre opus", submissions)
    if not any("deduplication mismatch" in result for result in results):
        failures.append(
            f"a probe-supplied refusal hid missing burst telemetry: {results}"
        )


def check(failures):
    check_the_absent_arm_reports_a_skip(failures)
    check_the_present_arm_counts_a_second_server(failures)
    check_a_failure_is_reported_whichever_arm_is_live(failures)
    check_burst_contention_requires_a_healthy_server(failures)
    check_the_probe_cannot_supply_burst_telemetry(failures)


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: missing psutil and burst contention are handled without hiding failures")


if __name__ == "__main__":
    main()

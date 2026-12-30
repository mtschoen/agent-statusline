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
from _server_concurrency_helpers import ProcessSnapshot, find_burst_survivors

# A pid the stand-in reports for its second server. Negative, so it can never
# collide with this process's own pid and can never name anything real.
_SECOND_SERVER_PID = -1
_UNSET = object()


class _FakePsutilError(Exception):
    """Stand-in for psutil.Error (e.g. AccessDenied / NoSuchProcess)."""


def _fake_process(pid, arguments, *, ppid=0, name="python.exe", environ=_UNSET):
    """Build one fake psutil.Process entry."""
    info = {"pid": pid, "ppid": ppid, "name": name, "cmdline": list(arguments)}
    if isinstance(environ, BaseException):
        return types.SimpleNamespace(info=info, environ=Mock(side_effect=environ))
    if callable(environ):
        return types.SimpleNamespace(info=info, environ=environ)
    if environ is not _UNSET:
        info["environ"] = environ
    return types.SimpleNamespace(info=info)


class _FakePsutil:
    """Stand-in psutil over (pid, cmdline) pairs or _fake_process entries."""

    Error = _FakePsutilError

    def __init__(self, processes):
        self.processes = [
            p if hasattr(p, "info") else _fake_process(p[0], p[1]) for p in processes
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
    """A psutil stand-in showing this process plus one scenario-owned second
    server started out of this checkout."""
    entry_point = os.path.join(suite._REPO, suite._SERVER_ENTRY_POINT)
    return _FakePsutil(
        [
            (os.getpid(), [sys.executable, os.path.abspath(__file__)]),
            _fake_process(
                _SECOND_SERVER_PID,
                [sys.executable, entry_point],
                ppid=os.getpid(),
            ),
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
        snapshot = suite._snapshot_python_processes()
        survivors = find_burst_survivors(
            snapshot, snapshot, owner_pid=os.getpid(), state_directory=suite._STATE_DIR
        )
        servers = suite._count_server_processes(_StateOnlyContext())
        lines, code = _reported([])
    if snapshot is not None or survivors:
        failures.append(
            f"without psutil snapshot must be None with no survivors, got {snapshot!r}"
        )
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
    """With psutil the counters have to see a second server and the survivor."""
    with _psutil_as(_second_server_stand_in()):
        snapshot = suite._snapshot_python_processes()
        survivors = find_burst_survivors(
            ProcessSnapshot([], {}),
            snapshot,
            owner_pid=os.getpid(),
            state_directory=suite._STATE_DIR,
        )
        servers = suite._count_server_processes(_StateOnlyContext())
        lines, code = _reported([])
    survivor_pids = [record.pid for record, _reason in survivors]
    if survivor_pids != [_SECOND_SERVER_PID]:
        failures.append(
            f"the survivor detector saw {survivor_pids}, expected [{_SECOND_SERVER_PID}]"
        )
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


def _simulate_orphan_check(before_procs, after_procs):
    """Run check_no_orphan_processes_remain in-process against two fake snapshots."""
    pool = Mock()
    pool.worker_count.return_value = 0
    context = types.SimpleNamespace(pool=pool, state_directory=suite._STATE_DIR)

    @contextlib.contextmanager
    def running_server(failures):
        del failures
        yield context

    psutil_seq = iter([_FakePsutil(before_procs), _FakePsutil(after_procs)])
    failures = []
    with (
        patch.multiple(
            suite, _running_server=running_server, _run_clients_in_parallel=Mock()
        ),
        patch.object(suite, "_psutil", side_effect=lambda: next(psutil_seq)),
    ):
        suite.check_no_orphan_processes_remain(failures)
    return failures


def _repo_proc(pid, script, ppid=1, environ=None):
    cmd = [sys.executable, os.path.join(suite._REPO, *script.split("/"))]
    return _fake_process(pid, cmd, ppid=ppid, environ=environ)


def _assert_single_failure(failures, label, results, required, forbidden=()):
    if len(results) != 1:
        failures.append(f"{label}: expected 1 failure, got {results}")
        return
    msg = results[0]
    failures.extend(
        f"{label}: missing {t!r} in {msg}" for t in required if t not in msg
    )
    failures.extend(
        f"{label}: unexpected {t!r} in {msg}" for t in forbidden if t in msg
    )


def check_unrelated_and_mixed_orphan_snapshots(failures):
    """Unrelated same-checkout Python processes must pass; a count-neutral swap
    with a real survivor must report only the scenario-owned survivor PID."""
    owner = os.getpid()
    me = _fake_process(owner, [sys.executable, __file__], ppid=1)
    other = {"CLAUDE_STATE_DIR": os.path.join(suite._STATE_DIR, "other-session")}
    unrelated = _simulate_orphan_check(
        [me],
        [
            me,
            _repo_proc(90001, "scripts/verify_render_claude.py", 1, other),
            _repo_proc(90002, "statusline_client.py", 88888, other),
            _repo_proc(90003, "scripts/verify_badge.py", 88888, _FakePsutilError()),
        ],
    )
    if unrelated:
        failures.append(f"unrelated same-checkout processes failed: {unrelated}")

    mixed = _simulate_orphan_check(
        [me, _repo_proc(93001, "scripts/verify_badge.py", 1, None)],
        [
            me,
            _repo_proc(93002, "scripts/verify_render_claude.py", 1, OSError("EACCES")),
            _repo_proc(93003, "statusline_client.py", owner, None),
        ],
    )
    _assert_single_failure(
        failures,
        "mixed",
        mixed,
        ("1 python processes outlived the burst", "pid=93003", "burst_owned=True"),
        forbidden=("93001", "93002"),
    )


def check_scenario_owned_orphan_survivors(failures):
    """Direct child, multi-hop descendant, and reparented CLAUDE_STATE_DIR
    survivors must fail with pid, ppid, burst_owned=True, and cmdline."""
    owner = os.getpid()
    me = _fake_process(owner, [sys.executable, __file__], ppid=1)
    srv = suite._SERVER_ENTRY_POINT
    descendants = _simulate_orphan_check(
        [me],
        [
            me,
            _repo_proc(91001, "statusline_client.py", owner, None),
            _fake_process(91002, ["/bin/sh", "-c", "python"], ppid=owner, name="sh"),
            _repo_proc(91003, srv, 91002, None),
        ],
    )
    _assert_single_failure(
        failures,
        "descendant",
        descendants,
        (
            "2 python processes outlived the burst",
            f"pid=91001 ppid={owner} burst_owned=True",
            "pid=91003 ppid=91002 burst_owned=True",
            "cmdline=",
        ),
    )
    non_norm = os.path.join(suite._STATE_DIR, ".")
    reparented = _simulate_orphan_check(
        [me],
        [me, _repo_proc(92001, srv, 1, lambda: {"CLAUDE_STATE_DIR": non_norm})],
    )
    _assert_single_failure(
        failures,
        "reparented",
        reparented,
        (
            "1 python processes outlived the burst",
            "pid=92001 ppid=1 burst_owned=True",
            "CLAUDE_STATE_DIR",
            "cmdline=",
        ),
    )


def check(failures):
    check_the_absent_arm_reports_a_skip(failures)
    check_the_present_arm_counts_a_second_server(failures)
    check_a_failure_is_reported_whichever_arm_is_live(failures)
    check_burst_contention_requires_a_healthy_server(failures)
    check_the_probe_cannot_supply_burst_telemetry(failures)
    check_unrelated_and_mixed_orphan_snapshots(failures)
    check_scenario_owned_orphan_survivors(failures)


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

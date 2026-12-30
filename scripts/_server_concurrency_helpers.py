"""Test telemetry and process fixtures for verify_server_concurrency.py."""

import atexit
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor

# The scripts directory and repository root.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify_client_fallback import (
    _hold_spawn_lock,
    _release_spawn_lock,
)
from verify_server_loop import _serving, _stop
from verify_server_protocol import _client_environment, _run_client
from verify_server_requests import _STATE_DIR, _claude_payload
from verify_server_socket import _socket_server

import statusline_client_support
from statusline_lib import server_jobs
from statusline_lib.server_info import read_server_info, server_info_path
from statusline_lib.server_jobs import WORKER_POOL_SIZE, WorkerPool

_CWD_COUNT = 4
_SPAWN_LOCK_PREFERENCE = "STATUSLINE_SPAWN_LOCK_STALE_SECONDS"
_HELD_SPAWN_LOCK_SECONDS = "3600"
_FALLBACK_AGE_PREFERENCE = "STATUSLINE_FALLBACK_MAXIMUM_AGE_SECONDS"
_UNUSABLE_FALLBACK_AGE_SECONDS = "0.001"

_CWD_ROOT = tempfile.mkdtemp(prefix="verify-server-concurrency-")
atexit.register(shutil.rmtree, _CWD_ROOT, ignore_errors=True)
_CWDS = []
for _index in range(_CWD_COUNT):
    _directory = os.path.join(_CWD_ROOT, f"cwd-{_index}")
    os.makedirs(_directory, exist_ok=True)
    _CWDS.append(_directory)


class RecordingWorkerPool(WorkerPool):
    """A WorkerPool subclass that records every submit() attempt and its
    verdict without changing any production pool behavior."""

    def __init__(self, size, runner, error_logger):
        super().__init__(size=size, runner=runner, error_logger=error_logger)
        self._telemetry_lock = threading.Lock()
        self._submissions = []

    def submit(self, kind, argument):
        accepted = super().submit(kind, argument)
        with self._telemetry_lock:
            self._submissions.append((kind, str(argument), accepted))
        return accepted

    def submissions(self):
        """A shallow snapshot of (kind, argument_str, accepted) in call order."""
        with self._telemetry_lock:
            return list(self._submissions)


class _Context:
    """What a check needs to drive one running server: the server itself, the
    port it bound, the pool whose ceiling is under test, the state directory
    it published server.json into, the environment a client subprocess
    inherits to find it, and the four directories the burst cycles."""

    def __init__(self, server, port, pool):
        self.server = server
        self.port = port
        self.pool = pool
        self.state_directory = _STATE_DIR
        self.environment = _client_environment(
            **{
                _SPAWN_LOCK_PREFERENCE: _HELD_SPAWN_LOCK_SECONDS,
                _FALLBACK_AGE_PREFERENCE: _UNUSABLE_FALLBACK_AGE_SECONDS,
            }
        )
        self.cwds = _CWDS


@contextlib.contextmanager
def running_server(failures, runner=None):
    """A bound server with a real worker pool, serving real datagrams on its
    own thread and shut down over the wire on the way out."""
    errors = []
    pool = RecordingWorkerPool(
        size=WORKER_POOL_SIZE,
        runner=server_jobs.run_refresh if runner is None else runner,
        error_logger=errors.append,
    )
    server = _socket_server(pool=pool)
    port = server.bind()
    _hold_spawn_lock()
    thread = _serving(server)
    try:
        yield _Context(server, port, pool)
    finally:
        _stop(server, port, thread, failures)
        _release_spawn_lock()
    if errors:
        failures.append(f"{len(errors)} refresh jobs raised, first {errors[0]!r}")


def payload(context, cwd_index, session_index=None):
    """One Claude Code payload for the burst."""
    if session_index is None:
        session_index = cwd_index
    return _claude_payload(
        cwd=context.cwds[cwd_index % _CWD_COUNT],
        session_id=f"concurrency-{session_index:04d}",
    )


_WRAPPER_SOURCE = """
import json
import os
import subprocess
import sys

command = json.loads(sys.argv[1])
payload_path = sys.argv[2]
pid_path = sys.argv[3]

with open(payload_path, "rb") as stdin_file:
    child = subprocess.Popen(
        command,
        stdin=stdin_file,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

temp_pid_path = f"{pid_path}.tmp"
with open(temp_pid_path, "w", encoding="utf-8") as f:
    f.write(str(child.pid))
os.replace(temp_pid_path, pid_path)

child.wait()
"""


def start_client_under_parent(command, payload_path, environment, pid_path):
    """Launch a wrapper parent process that starts a client with stdin fed from
    payload_path, writes the client child's PID atomically to pid_path, and
    waits for it."""
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            _WRAPPER_SOURCE,
            json.dumps(command),
            payload_path,
            pid_path,
        ],
        env=environment,
    )


def command_lines(psutil_module):
    """(pid, command line) for every live Python interpreter psutil can see."""
    if psutil_module is None:
        return None
    lines = []
    with contextlib.suppress(Exception):
        for process in psutil_module.process_iter(
            ["pid", "name", "cmdline"], ad_value=None
        ):
            name = os.path.basename(process.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            arguments = process.info.get("cmdline") or []
            lines.append((process.info.get("pid"), " ".join(arguments)))
    return lines


def names_this_repository(line, repo):
    """Whether a command line names this checkout."""
    return os.path.normcase(repo) in os.path.normcase(line)


def count_server_processes(context, psutil_module, server_entry_point, repo):
    """How many distinct live servers this checkout has, by pid."""
    pids = {os.getpid()}
    info = read_server_info(server_info_path(context.state_directory))
    if info is not None:
        pid = info.get("pid")
        if isinstance(pid, int) and (
            psutil_module is None or psutil_module.pid_exists(pid)
        ):
            pids.add(pid)
    for pid, line in command_lines(psutil_module) or ():
        if server_entry_point in line and names_this_repository(line, repo):
            pids.add(pid)
    return len(pids)


ProcessRecord = namedtuple("ProcessRecord", ("pid", "ppid", "cmdline", "environ"))
ProcessSnapshot = namedtuple("ProcessSnapshot", ("processes", "ppids"))


def _read_process_environ(process, info, psutil_error):
    if "environ" in info:
        return info["environ"]
    reader = getattr(process, "environ", None)
    if not callable(reader):
        return None
    try:
        return reader()
    except (OSError, psutil_error):
        return None


def snapshot_python_processes(psutil_module):
    """Snapshot live Python processes and the full pid->ppid map, or None."""
    if psutil_module is None:
        return None
    psutil_error = getattr(psutil_module, "Error", OSError)
    processes, ppids = [], {}
    try:
        for process in psutil_module.process_iter(
            ["pid", "ppid", "name", "cmdline"], ad_value=None
        ):
            info = process.info
            pid, ppid = info.get("pid"), info.get("ppid")
            if isinstance(pid, int):
                ppids[pid] = ppid
            if (
                not os.path.basename(info.get("name") or "")
                .lower()
                .startswith("python")
            ):
                continue
            cmdline = " ".join(info.get("cmdline") or [])
            environ = _read_process_environ(process, info, psutil_error)
            processes.append(ProcessRecord(pid, ppid, cmdline, environ))
    except (OSError, psutil_error):
        pass
    return ProcessSnapshot(processes, ppids)


def burst_ownership_reason(record, ppids, *, owner_pid, state_directory):
    """Return why `record` belongs to this concurrency scenario, or None."""
    if record.pid == owner_pid:
        return None
    seen, cursor = {record.pid}, record.ppid
    while isinstance(cursor, int) and cursor > 0 and cursor not in seen:
        if cursor == owner_pid:
            return "descendant of test process"
        seen.add(cursor)
        cursor = ppids.get(cursor)
    if state_directory and isinstance(record.environ, dict):
        candidate = record.environ.get("CLAUDE_STATE_DIR")
        if isinstance(candidate, str) and candidate:
            expected = os.path.normcase(os.path.normpath(state_directory))
            if os.path.normcase(os.path.normpath(candidate)) == expected:
                return "matches scenario CLAUDE_STATE_DIR"
    return None


def find_burst_survivors(before, after, *, owner_pid, state_directory):
    """Return (ProcessRecord, reason) pairs for new scenario-owned survivors."""
    if before is None or after is None:
        return []
    before_owned = {
        rec.pid
        for rec in before.processes
        if burst_ownership_reason(
            rec, before.ppids, owner_pid=owner_pid, state_directory=state_directory
        )
        is not None
    }
    survivors = []
    for rec in after.processes:
        if rec.pid in before_owned:
            continue
        reason = burst_ownership_reason(
            rec, after.ppids, owner_pid=owner_pid, state_directory=state_directory
        )
        if reason is not None:
            survivors.append((rec, reason))
    return survivors


def format_burst_survivors(survivors):
    """Format survivor diagnostics with PID, PPID, ownership reason, and cmdline."""
    details = "; ".join(
        f"pid={rec.pid} ppid={rec.ppid} burst_owned=True ({reason}) cmdline={rec.cmdline!r}"
        for rec, reason in survivors
    )
    return (
        f"{len(survivors)} python processes outlived the burst;"
        f" the render path must leave nothing behind: {details}"
    )


def run_clients_in_parallel(context, count, cwd_count, client_kind):
    """`count` real client subprocesses at once."""

    def one(index):
        return _run_client(
            context, client_kind, payload(context, index % cwd_count, index)
        )

    with ThreadPoolExecutor(max_workers=count) as executor:
        return list(executor.map(one, range(count)))


def wedged(entered, count, timeout_seconds):
    """True once `count` refresh jobs have reported that they are blocked."""
    return all(entered.acquire(timeout=timeout_seconds) for _ in range(count))


def expected_fallbacks(context, count, cwd_count):
    """The fallback line each client in the burst would print if the server
    failed to answer."""
    return [
        statusline_client_support.minimal_line(
            payload(context, index % cwd_count, index)
        ).strip()
        for index in range(count)
    ]

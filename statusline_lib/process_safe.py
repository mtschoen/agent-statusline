# Vendored from schoen-lab packages/process_safe/src/process_safe/process.py
# at commit 32a52ba6d52158f3b39bebdfbd4df0282aff226a. This repo has no
# dependency manager step (it runs on the system `py -3` interpreter with no
# hard deps), so the module is copied in verbatim rather than pulled in as a
# package; process_safe is itself pure stdlib, so nothing here adds a
# dependency. Port fixes upstream first, then re-vendor with the new SHA --
# do not diverge the two copies otherwise.
#
# Seven intentional deviations from the upstream source, all itemized below.
# - the two `# pragma: no cover` markers on the defensive except branches are
#   dropped, since this repo's coverage gate (AGENTS.md) runs with no
#   exclusions -- scripts/verify_process_safe.py exercises both branches.
# - the kill()'s try/except/pass is rewritten as contextlib.suppress to
#   satisfy this repo's ruff SIM105, which upstream doesn't enable.
# - reader()'s bare `except Exception` is narrowed to (OSError, ValueError)
#   -- the realistic failure modes for a pipe vanishing mid-read or already
#   being closed -- to satisfy this repo's aislop broad-except gate.
# - run_captured/spawn_detached layer a STARTUPINFO(SW_HIDE) on top of
#   CREATE_NO_WINDOW via _windows_hidden_kwargs: Windows 11 / Windows Terminal
#   ignore CREATE_NO_WINDOW alone, and without the extra layer the statusline's
#   detached SWR refresh children flash a console on Windows. Upstream
#   process_safe carries the same fix now -- reconcile on the next re-vendor.
# - run_captured decodes the child's output as UTF-8 with errors="replace"
#   instead of the locale default (cp1252 on Windows), which mangled non-ASCII
#   output (agent-statusline#64). Upstream has the same default since schoen-lab
#   commit 679af2a0fac53f15402c61362901b3b366aac3dc -- reconcile on the next
#   re-vendor.
# - run_captured isolates the child in its own process group (new session on
#   POSIX, CREATE_NEW_PROCESS_GROUP on Windows) and the timeout path kills the
#   whole tree (_kill_process_tree: killpg / taskkill /T) rather than only the
#   direct child. Upstream reaches the same result through a Job Object plus a
#   /proc descendant sweep (schoen-lab#1330); that machinery is several hundred
#   lines of ctypes with Windows-only pragmas this repo's coverage gate forbids,
#   so the vendored copy carries the small form. The bug it closes: a timed-out
#   `git diff` left its `git-lfs filter-process` grandchild hashing a 21 GB
#   working tree, one survivor per refresh, until they starved the disk
#   (agent-statusline, 2026-10-13).
# - spawn-option dicts and detached stdout/stderr parameters are typed with
#   `Any` / `int | IO[Any] | None` instead of `object` so pyright validates
#   `subprocess.Popen` calls cleanly with no behavior change (agent-statusline#120,
#   2026-12-21 owner ruling permitting a local typing-only exception).
"""Sanctioned subprocess wrapper - THE ONLY module allowed to call subprocess.

This is the `process_safe` package: a tiny, zero-dependency home for the one
subprocess pattern every schoen-lab package is allowed to use. The reason it
exists is bpo-31935: ``subprocess.run(capture_output=True, timeout=...)`` can
wedge *forever* on Windows when the child spawns a grandchild that inherits the
stdout pipe - CPython's timeout kills only the direct child, the grandchild
holds the pipe open, and the call never returns. This hung ``add_task`` for
~4h once (see project_tracker #105, which moved that one path to pygit2).

``run_captured`` dodges the whole class by reading the child's pipes in a
daemon thread we can *abandon*: on timeout we kill the child and raise, rather
than blocking on the read.

ruff TID251 bans ``subprocess.run``/``Popen``/etc. in the consuming packages
(``project_tracker``, ``pr_crew``); TID251 is NOT enabled here because this
module is the sanctioned home. New code that needs to shell out must call
``run_captured`` / ``run_inherit`` / ``spawn_detached`` here - never
``subprocess`` directly.

The one consumer that keeps its own ``# noqa: TID251`` is
``pr_crew.harness._stream``: it streams a child's stdout/stderr line-by-line
under a live budget (terminate-then-kill), a fundamentally different shape from
the capture-at-end ``run_captured``; it drains continuously and never blocks on
a capture-with-timeout, so it is not exposed to bpo-31935.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from dataclasses import dataclass
from typing import IO, Any

# How long the timeout path waits for `taskkill /T` itself before giving up on
# it and falling back to a direct kill. Bounded so a wedged taskkill can never
# turn a 2 s git budget into an open-ended wait on the worker pool.
_TREE_KILL_TIMEOUT_SECONDS = 3


def _windows_hidden_kwargs() -> dict[str, Any]:
    """creationflags + startupinfo that keep a child's console window hidden.

    ``CREATE_NO_WINDOW`` alone is not enough on Windows 11 / Windows Terminal,
    which frequently ignore it and still flash a console for ``python.exe`` /
    ``git.exe`` children; a ``STARTUPINFO`` carrying ``SW_HIDE`` is layered on
    top. Mirrors the upstream ``process_safe`` fix - this vendored copy must
    carry it too because the statusline's detached SWR refresh children are
    spawned from a console-less context and would otherwise flash on Windows.
    ``getattr`` guards keep the ``nt`` arm exercisable on any host.
    """
    kwargs: dict[str, Any] = {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    startupinfo_type = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_type is not None:
        startupinfo = startupinfo_type()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _captured_spawn_kwargs() -> dict[str, Any]:
    """Popen kwargs for run_captured's child: hidden window plus its own
    process group on Windows (``CREATE_NEW_PROCESS_GROUP``, ``getattr``-guarded
    so the nt arm is exercisable on any host), a new session on POSIX. The
    group is what lets the timeout path take down everything the child
    spawned, not just the child."""
    if os.name == "nt":
        kwargs = _windows_hidden_kwargs()
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        return kwargs
    return {"start_new_session": True}


def _kill_process_tree(process: subprocess.Popen) -> None:
    """Best-effort kill of *process* and every descendant.

    On Windows ``taskkill /T /F`` walks the PID tree (the only stdlib-free way
    to reach a grandchild there); on POSIX the child leads its own session, so
    ``killpg`` reaches the whole group. Either way the direct ``kill()`` runs
    last as the backstop. Nothing here raises: the caller is already unwinding
    a ``ProcessTimeout`` and a kill that fails because the tree is gone is the
    outcome we wanted.

    Known gap, kept deliberately small: on Windows a grandchild whose parent
    has already exited is unreachable by PID tree, which is what upstream's
    Job Object closes. The statusline's one real offender (a live ``git diff``
    feeding a ``git-lfs filter-process``) is a live tree and is covered.
    """
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_TREE_KILL_TIMEOUT_SECONDS,
                **_windows_hidden_kwargs(),
            )
    else:
        with contextlib.suppress(OSError):  # group already gone
            os.killpg(process.pid, getattr(signal, "SIGKILL", 9))
    with contextlib.suppress(OSError):  # child already gone
        process.kill()


@dataclass(frozen=True)
class ProcessResult:
    """Captured outcome of a finished command."""

    returncode: int
    stdout: str
    stderr: str


class ProcessTimeout(Exception):
    """Raised when a captured command does not finish within its timeout.

    Carries ``command`` and ``timeout`` so callers can build their own messages.
    """

    def __init__(self, command: list[str], timeout: float) -> None:
        self.command = command
        self.timeout = timeout
        super().__init__(f"command timed out after {timeout}s: {command}")


def run_captured(
    command: list[str],
    *,
    cwd: str | None = None,
    timeout: float,
    text: bool = True,
    env: dict[str, str] | None = None,
    check: bool = False,
) -> ProcessResult:
    """Run *command*, capturing stdout+stderr, with a timeout that can't wedge.

    Reads the child's pipes in a daemon thread; on timeout the child is killed
    and ``ProcessTimeout`` is raised rather than blocking on the read
    (bpo-31935). Launch failures (``OSError`` / ``FileNotFoundError`` from
    ``Popen``) propagate to the caller, matching plain ``subprocess`` semantics.

    *env*, when given, replaces the child's environment (same semantics as
    ``subprocess``); ``None`` inherits the parent's. *check*, when ``True``,
    raises ``subprocess.CalledProcessError`` on a non-zero exit (with stdout/
    stderr attached) so callers that relied on ``subprocess.run(check=True)``
    can keep their existing ``except CalledProcessError`` handling.
    """
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        env=env,
        close_fds=True,
        **_captured_spawn_kwargs(),
    )

    captured: dict[str, str] = {}

    def reader() -> None:
        try:
            out, err = process.communicate()
            captured["out"] = out or ""
            captured["err"] = err or ""
        except (OSError, ValueError):  # pipe vanished mid-read, or already closed
            pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    thread.join(timeout)

    if thread.is_alive():
        _kill_process_tree(process)
        raise ProcessTimeout(command, timeout)

    result = ProcessResult(
        returncode=process.returncode,
        stdout=captured.get("out", ""),
        stderr=captured.get("err", ""),
    )
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode,
            command,
            output=result.stdout,
            stderr=result.stderr,
        )
    return result


def run_inherit(command: list[str]) -> int:
    """Run *command* with inherited stdio (streams to the console); return rc.

    For interactive/administrative commands (e.g. ``sudo systemctl restart``)
    where the operator should see live output and nothing is captured - so the
    bpo-31935 pipe-inheritance hang does not apply.
    """
    return subprocess.run(command).returncode


def spawn_detached(
    command: list[str],
    *,
    stdout: int | IO[Any] | None = None,
    stderr: int | IO[Any] | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.Popen:
    """Start *command* as a detached background process; return immediately.

    The child runs in its own session (POSIX) or a new hidden process group
    (Windows) so it outlives the spawning request (fire-and-forget). stdio is
    discarded by default; pass open file handles via *stdout*/*stderr* to
    redirect (e.g. a per-run log file - the child inherits the fd, so the
    caller must NOT close it). *env*, when given, replaces the child's
    environment. Detached spawns capture nothing and never wait, so the
    bpo-31935 capture+timeout hang does not apply here. Launch failures
    (``OSError``) propagate.
    """
    detach_kwargs: dict[str, Any]
    if os.name == "nt":
        detach_kwargs = _windows_hidden_kwargs()
        # getattr-guarded like _windows_hidden_kwargs above: the constant is
        # Windows-only, and the nt arm has to stay runnable on any host for
        # the cross-platform checks to reach it.
        detach_kwargs["creationflags"] |= getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        detach_kwargs = {"start_new_session": True}
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if stdout is None else stdout,
        stderr=subprocess.DEVNULL if stderr is None else stderr,
        env=env,
        **detach_kwargs,
    )

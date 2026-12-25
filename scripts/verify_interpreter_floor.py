"""Verify what the statusline wrappers do when no Python 3.9+ is on PATH:
one message naming what is missing, nothing cached, and recovery as soon as a
good interpreter appears.

Run from anywhere; imports / resolves from agent-statusline by path.
"""

import os
import shutil
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from python_floor import MIN_PYTHON
from scripts.verify_interpreter_probe import _clean_test_environment, _run_probe
from statusline_lib.process_safe import run_captured

_TEXT_ENCODING = "utf-8"
_MOCK_BIN_PREFIX = "statusline-mock-bin-"
_STATE_DIR_PREFIX = "statusline-state-"
_TIMEOUT_SECONDS = 10


def _write_executable(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w", encoding=_TEXT_ENCODING, newline="\n") as f:
        f.write(f"#!/bin/sh\n{body}\n")
    os.chmod(path, 0o755)


def _check_no_suitable_python(failures, bash_bin):
    """A PATH holding only a too-old python3: every wrapper says what is
    missing, nothing is cached, and a later good interpreter is picked up."""
    with (
        tempfile.TemporaryDirectory(prefix=_MOCK_BIN_PREFIX) as bin_dir,
        tempfile.TemporaryDirectory(prefix=_STATE_DIR_PREFIX) as state_dir,
    ):
        for tool in ("dirname", "mkdir", "mv", "rm", "date"):
            real = shutil.which(tool)
            if real is not None:
                real = real.replace("\\", "/")
                _write_executable(bin_dir, tool, f'exec "{real}" "$@"')
        # Runs anything but the version check, like a real 3.8 would.
        _write_executable(
            bin_dir, "python3", 'case "$2" in *version_info*) exit 1 ;; esac'
        )
        env = _clean_test_environment(state_dir)
        env["PATH"] = bin_dir
        env["CLAUDE_STATE_DIR"] = state_dir
        cache_file = os.path.join(state_dir, ".statusline-interpreter-cache")
        for script, exit_code, stream in (
            ("statusline-command.sh", 0, "stdout"),
            ("qwen-statusline-command.sh", 0, "stdout"),
            ("kimi-statusline-command.sh", 0, "stdout"),
            ("subagent-statusline.sh", 1, "stderr"),
        ):
            result = run_captured(
                [bash_bin, os.path.join(REPO, script)],
                timeout=_TIMEOUT_SECONDS,
                env=env,
                check=False,
            )
            said = getattr(result, stream).strip()
            if result.returncode != exit_code or "Python 3.9 or newer" not in said:
                failures.append(
                    f"{script} without a suitable Python: exit {result.returncode}, "
                    f"{stream} {said!r}"
                )
            if len(said.splitlines()) != 1:
                failures.append(f"{script} should print one line, got {said!r}")
        if os.path.exists(cache_file):
            failures.append("a failed probe must not be cached")

        # A cache entry from the unchecked probe must not be trusted.
        python3_path = run_captured(
            [bash_bin, "-c", "command -v python3"],
            timeout=_TIMEOUT_SECONDS,
            env=env,
            check=False,
        ).stdout.strip()
        with open(cache_file, "w", encoding=_TEXT_ENCODING, newline="\n") as f:
            f.write(f"{int(time.time())}\n|{python3_path}|\npython3\n")
        probe_path = os.path.join(REPO, "interpreter-probe.sh")
        stale = _run_probe(env, probe_path, bash_bin)
        if stale.stdout.strip():
            failures.append(f"unverified cache entry was used: {stale.stdout!r}")

        _write_executable(bin_dir, "python3", "exit 0")
        recovered = _run_probe(env, probe_path, bash_bin)
        if recovered.stdout.strip() != "python3":
            failures.append(
                f"a newly installed Python should be found, got {recovered.stdout!r}"
            )

    with open(os.path.join(REPO, "interpreter-probe.sh"), encoding=_TEXT_ENCODING) as f:
        if f"sys.version_info[:2] >= {MIN_PYTHON}" not in f.read():
            failures.append("probe floor drifted from python_floor.MIN_PYTHON")


def _check_installer_without_python(failures, bash_bin):
    """install.sh with no interpreter at all names what to install."""
    with tempfile.TemporaryDirectory(prefix=_MOCK_BIN_PREFIX) as bin_dir:
        real = shutil.which("dirname")
        if real is not None:
            real = real.replace("\\", "/")
            _write_executable(bin_dir, "dirname", f'exec "{real}" "$@"')
        env = _clean_test_environment(bin_dir)
        env["PATH"] = bin_dir
        result = run_captured(
            [bash_bin, os.path.join(REPO, "install.sh")],
            timeout=_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
    said = result.stderr.strip()
    if result.returncode != 1 or "Install Python 3.9" not in said:
        failures.append(
            f"install.sh without Python: exit {result.returncode}, stderr {said!r}"
        )
    if len(said.splitlines()) != 1:
        failures.append(f"install.sh should print one line, got {said!r}")


def main():
    failures = []
    bash_bin = shutil.which("bash")
    if bash_bin is not None:
        _check_no_suitable_python(failures, bash_bin)
        _check_installer_without_python(failures, bash_bin)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: the wrappers report a missing Python 3.9+ and recover from it")


if __name__ == "__main__":
    main()

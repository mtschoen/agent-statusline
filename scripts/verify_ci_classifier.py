#!/usr/bin/env python3
"""Verify ci/classify-changed-paths.py (the aislop pin-only classifier).

Real git repositories in a temp directory: a pin-only diff, the pin plus
another path, a branch behind its base (base-side paths must not count), a
push to the default branch, and an empty diff. Run from anywhere.
"""

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLASSIFIER = os.path.join(ROOT, "ci", "classify-changed-paths.py")
_spec = importlib.util.spec_from_file_location("classify_changed_paths", CLASSIFIER)
assert _spec is not None and _spec.loader is not None
classifier = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(classifier)

sys.path.insert(0, ROOT)
from statusline_lib.process_safe import run_captured

PIN = ".aislop/fork-commit"
_IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def _run(directory, *arguments):
    run_captured(
        ["git", *_IDENTITY, *arguments], cwd=directory, timeout=60.0, check=True
    )


def _commit(directory, name, text):
    path = os.path.join(directory, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    _run(directory, "add", "-A")
    _run(directory, "commit", "-m", f"edit {name}")


def _repository(directory):
    _run(directory, "init", "-b", "main")
    _commit(directory, PIN, "a" * 40)
    _commit(directory, "statusline.py", "x = 1\n")
    _run(directory, "checkout", "-b", "feature")


def _classify(directory, environment):
    previous = os.getcwd()
    os.chdir(directory)
    try:
        return classifier.classify(environment)
    finally:
        os.chdir(previous)


def _cli(directory, output_path):
    environment = dict(os.environ)
    environment.update(
        GITHUB_EVENT_NAME="pull_request",
        GITHUB_BASE_REF="main",
        GITHUB_OUTPUT=output_path,
    )
    run_captured(
        [sys.executable, CLASSIFIER],
        cwd=directory,
        env=environment,
        timeout=60.0,
        check=True,
    )
    with open(output_path, encoding="utf-8") as handle:
        return handle.read()


def main():
    failures = []

    def check(label, actual, expected):
        if actual != expected:
            failures.append(f"{label}: expected {expected!r}, got {actual!r}")

    workflow_path = os.path.join(ROOT, ".gitea", "workflows", "ci.yml")
    with open(workflow_path, encoding="utf-8") as handle:
        workflow = handle.read()
    guard = (
        "!cancelled() && !(needs.changes.result == 'success' && "
        "needs.changes.outputs.pin_only == 'true')"
    )
    check(
        "failed classifier still runs lint and core jobs",
        workflow.count(f"if: ${{{{ {guard} }}}}\n"),
        2,
    )
    linux_guard = guard + " && vars.LINUX_CI != 'off'"
    check(
        "failed classifier preserves the Linux switch",
        workflow.count(f"if: ${{{{ {linux_guard} }}}}\n"),
        2,
    )
    windows_guard = guard + " && vars.WINDOWS_CI != 'off'"
    check(
        "failed classifier preserves the Windows switch",
        workflow.count(f"if: ${{{{ {windows_guard} }}}}\n"),
        1,
    )

    with tempfile.TemporaryDirectory() as directory:
        origin = os.path.join(directory, "origin.git")
        work = os.path.join(directory, "work")
        checkout = os.path.join(directory, "checkout")
        os.mkdir(work)
        _repository(work)
        _run(work, "checkout", "main")
        _run(directory, "clone", "--bare", work, origin)
        _run(directory, "clone", "--depth=1", Path(origin).as_uri(), checkout)
        _run(checkout, "checkout", "-b", "feature")
        _commit(checkout, PIN, "b" * 40)
        _run(checkout, "push", "origin", "feature")
        _commit(work, "statusline_lib/base_side.py", "y = 2\n")
        _run(work, "push", origin, "main")
        check(
            "depth-one behind-base pin-only CLI",
            _cli(checkout, os.path.join(directory, "pin-only-output.txt")),
            "pin_only=true\n",
        )

        _commit(checkout, "README.md", "hi\n")
        _run(checkout, "push", "origin", "feature")
        check(
            "mixed CLI",
            _cli(checkout, os.path.join(directory, "mixed-output.txt")),
            "pin_only=false\n",
        )

    with tempfile.TemporaryDirectory() as directory:
        _repository(directory)
        check("empty diff is not pin only", classifier.is_pin_only([]), False)
        _commit(directory, PIN, "b" * 40)
        push = {"GITHUB_EVENT_NAME": "push", "GITHUB_BASE_REF": ""}
        check("push runs everything", _classify(directory, push), False)
        no_base = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_BASE_REF": ""}
        check(
            "pull request without base runs everything",
            _classify(directory, no_base),
            False,
        )
        unfetchable = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_BASE_REF": "main"}
        check("failed fetch fails open", _classify(directory, unfetchable), False)

    if failures:
        print("\n".join(failures))
        return 1
    print("verify_ci_classifier: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Decide whether a pull request changes only the aislop pin (stdlib only).

An aislop pin bump edits `.aislop/fork-commit` and nothing else, so the build
and test jobs have nothing to verify. This script computes the changed paths
against the MERGE BASE of the pull request's base branch and HEAD (never the
moving base tip, which would count base-side commits when the branch is
behind) and writes `pin_only=true|false` to $GITHUB_OUTPUT.

Fails open: anything other than a pull_request event, a failed fetch, or a
missing merge base reports `pin_only=false`, so the jobs run in full. The
decision uses changed paths only, never the title, author or labels.
"""

from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from statusline_lib.process_safe import ProcessTimeout, run_captured

PIN_PATH = ".aislop/fork-commit"
FETCH_DEPTH = "1000"
GIT_TIMEOUT_SECONDS = 120.0


def _git(*arguments: str) -> str:
    return run_captured(
        ["git", *arguments], timeout=GIT_TIMEOUT_SECONDS, check=True
    ).stdout


def changed_paths(base_ref: str, head_ref: str = "HEAD") -> list[str]:
    """Paths changed on head_ref since its merge base with base_ref."""
    merge_base = _git("merge-base", base_ref, head_ref).strip()
    return _git("diff", "--name-only", merge_base, head_ref).splitlines()


def is_pin_only(paths: list[str]) -> bool:
    return paths == [PIN_PATH]


def classify(environment: dict) -> bool:
    base_branch = environment.get("GITHUB_BASE_REF", "")
    if environment.get("GITHUB_EVENT_NAME") != "pull_request" or not base_branch:
        return False
    try:
        head_sha = _git("rev-parse", "HEAD").strip()
        _git("fetch", "--no-tags", f"--depth={FETCH_DEPTH}", "origin", base_branch)
        base_sha = _git("rev-parse", "FETCH_HEAD").strip()
        _git("fetch", "--no-tags", f"--depth={FETCH_DEPTH}", "origin", head_sha)
        paths = changed_paths(base_sha, head_sha)
    except (subprocess.CalledProcessError, ProcessTimeout, OSError) as error:
        print(f"Changed-path detection failed, running in full: {error}")
        return False
    print(f"Changed paths vs {base_branch} (merge base):")
    print("\n".join(paths))
    return is_pin_only(paths)


def main() -> int:
    pin_only = classify(dict(os.environ))
    line = f"pin_only={'true' if pin_only else 'false'}"
    print(line)
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

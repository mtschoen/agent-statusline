#!/usr/bin/env python3
"""Portable runner for scripts/verify_*.py across Linux, Windows, and macOS."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from statusline_lib.process_safe import run_inherit

DEFAULT_SCRIPTS_DIR = REPO_ROOT / "scripts"
DEFAULT_OS_SPECIFIC_LIST = REPO_ROOT / "ci" / "os-specific-scripts.txt"
COVERAGE_INCLUDE = "statusline_lib/*"


def load_os_specific_names(list_path: Path) -> list[str]:
    """Read and validate script filenames from an OS-specific list file."""
    names: list[str] = []
    seen: set[str] = set()
    for line_no, raw in enumerate(
        list_path.read_text(encoding="utf-8").splitlines(), 1
    ):
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        if "/" in entry or "\\" in entry or ".." in entry:
            raise ValueError(f"{list_path}:{line_no}: invalid script name {entry!r}")
        filename = entry if entry.endswith(".py") else f"{entry}.py"
        if filename in seen:
            raise ValueError(f"{list_path}:{line_no}: duplicate entry {filename!r}")
        seen.add(filename)
        names.append(filename)
    if not names:
        raise ValueError(f"{list_path}: script list is empty")
    return names


def resolve_scripts(
    scripts_dir: Path,
    *,
    only_os_specific: bool,
    os_specific_list: Path,
) -> list[Path]:
    """Return the ordered list of verify scripts to run."""
    if not scripts_dir.is_dir():
        raise ValueError(f"scripts directory does not exist: {scripts_dir}")
    if only_os_specific:
        names = load_os_specific_names(os_specific_list)
        paths = [scripts_dir / name for name in names]
        missing = [p.name for p in paths if not p.is_file()]
        if missing:
            raise ValueError(
                f"missing OS-specific script(s) in {scripts_dir}: {', '.join(missing)}"
            )
        return paths
    paths = sorted(p for p in scripts_dir.glob("verify_*.py") if p.is_file())
    if not paths:
        raise ValueError(f"no verify_*.py scripts found in {scripts_dir}")
    return paths


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run scripts/verify_*.py portably.")
    parser.add_argument("--only-os-specific", action="store_true")
    parser.add_argument(
        "--os-specific-list", type=Path, default=DEFAULT_OS_SPECIFIC_LIST
    )
    parser.add_argument("--scripts-dir", type=Path, default=DEFAULT_SCRIPTS_DIR)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--coverage-json", type=Path, default=None)
    return parser


def _display_name(script: Path) -> str:
    try:
        return script.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return script.name


def main(
    argv: list[str] | None = None,
    *,
    runner: Callable[[list[str]], int] | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    if args.coverage_json is not None and not args.coverage:
        print("run-verify: --coverage-json requires --coverage", file=sys.stderr)
        return 2
    try:
        scripts = resolve_scripts(
            args.scripts_dir,
            only_os_specific=args.only_os_specific,
            os_specific_list=args.os_specific_list,
        )
    except (OSError, ValueError) as error:
        print(f"run-verify: {error}", file=sys.stderr)
        return 1

    run = run_inherit if runner is None else runner
    py = sys.executable
    if args.coverage and run([py, "-m", "coverage", "erase"]) != 0:
        print("run-verify: coverage erase failed", file=sys.stderr)
        return 1

    failed: list[str] = []
    for script in scripts:
        label = _display_name(script)
        print(f"=== {label} ===", flush=True)
        arg = os.fspath(script)
        cmd = [py, "-m", "coverage", "run", "-a", arg] if args.coverage else [py, arg]
        if run(cmd) != 0:
            failed.append(label)

    cov_failed = False
    if args.coverage:
        include = f"--include={COVERAGE_INCLUDE}"
        if (
            run([py, "-m", "coverage", "report", "-m", include, "--fail-under=100"])
            != 0
        ):
            cov_failed = True
        if args.coverage_json is not None:
            out = os.fspath(args.coverage_json)
            if run([py, "-m", "coverage", "json", include, "-o", out]) != 0:
                cov_failed = True

    if failed:
        print(
            f"run-verify: {len(failed)}/{len(scripts)} script(s) failed: {', '.join(failed)}",
            file=sys.stderr,
            flush=True,
        )
        return 1
    if cov_failed:
        print(
            "run-verify: coverage gate or JSON export failed",
            file=sys.stderr,
            flush=True,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

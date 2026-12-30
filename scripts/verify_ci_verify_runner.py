#!/usr/bin/env python3
"""Verify ci/run-verify.py, ci/post-coverage-status.py, and CI workflow contracts."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UTF8 = "utf-8"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_verify = _load("ci_run_verify", "ci/run-verify.py")
post_coverage = _load("ci_post_coverage_status", "ci/post-coverage-status.py")
post_aislop = _load("ci_post_aislop_status", "ci/post-aislop-status.py")


def _job_block(text: str, job_id: str) -> str:
    pat = rf"^  {re.escape(job_id)}:\n(.*?)(?=^  [a-zA-Z0-9_-]+:\n|\Z)"
    m = re.search(pat, text, flags=re.MULTILINE | re.DOTALL)
    return m.group(1) if m else ""


def _sample_scripts(tmp_path: Path) -> Path:
    d = tmp_path / "scripts"
    d.mkdir()
    for name in ("verify_b.py", "verify_a.py", "helper.py"):
        (d / name).write_text("pass\n", encoding=UTF8)
    return d


def _run_list(sdir: Path, lst: Path, runner) -> int:
    argv = [
        "--scripts-dir",
        str(sdir),
        "--only-os-specific",
        "--os-specific-list",
        str(lst),
    ]
    return run_verify.main(argv, runner=runner)


def _check_selection(check) -> None:
    real = run_verify.resolve_scripts(
        ROOT / "scripts",
        only_os_specific=True,
        os_specific_list=ROOT / "ci" / "os-specific-scripts.txt",
    )
    check("real os-specific count", len(real), 16)
    check("real os-specific exist", all(p.is_file() for p in real), True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sdir = _sample_scripts(tmp_path)
        seen: list[list[str]] = []

        def rec(cmd: list[str]) -> int:
            seen.append(cmd)
            return 0

        check(
            "default exit", run_verify.main(["--scripts-dir", str(sdir)], runner=rec), 0
        )
        check(
            "default order",
            [Path(c[-1]).name for c in seen],
            ["verify_a.py", "verify_b.py"],
        )

        empty = tmp_path / "empty"
        empty.mkdir()
        rc = run_verify.main(["--scripts-dir", str(empty)], runner=lambda _: 0)
        check("empty dir fails", rc, 1)

        lst = tmp_path / "list.txt"
        lst.write_text("# comment\n\nverify_b\n", encoding=UTF8)
        seen.clear()
        check("os-specific exit", _run_list(sdir, lst, rec), 0)
        check("os-specific scripts", [Path(c[-1]).name for c in seen], ["verify_b.py"])

        bad = (
            ("missing", "verify_missing\n"),
            ("empty", "# only comment\n\n"),
            ("duplicate", "verify_a\nverify_a.py\n"),
            ("traversal", "../verify_a\n"),
            ("slash", "sub/verify_a\n"),
        )
        for label, content in bad:
            p = tmp_path / f"{label}.txt"
            p.write_text(content, encoding=UTF8)
            check(f"reject {label}", _run_list(sdir, p, lambda _: 0) != 0, True)


def _check_execution(check) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sdir = _sample_scripts(tmp_path)
        seen: list[list[str]] = []

        def fail_first(cmd: list[str]) -> int:
            seen.append(cmd)
            return 1 if Path(cmd[-1]).name == "verify_a.py" else 0

        rc = run_verify.main(["--scripts-dir", str(sdir)], runner=fail_first)
        check("failure exit", rc, 1)
        check(
            "collects all",
            [Path(c[-1]).name for c in seen],
            ["verify_a.py", "verify_b.py"],
        )

        no_cov = [
            "--scripts-dir",
            str(sdir),
            "--coverage-json",
            str(tmp_path / "c.json"),
        ]
        check(
            "json without coverage",
            run_verify.main(no_cov, runner=lambda _: 0) != 0,
            True,
        )

        cov_json = tmp_path / "cov.json"
        seen.clear()

        def cov_runner(cmd: list[str]) -> int:
            seen.append(cmd)
            return 1 if "report" in cmd or Path(cmd[-1]).name == "verify_a.py" else 0

        cov_args = [
            "--scripts-dir",
            str(sdir),
            "--coverage",
            "--coverage-json",
            str(cov_json),
        ]
        check("coverage exit", run_verify.main(cov_args, runner=cov_runner), 1)
        expected_seq = [
            ["-m", "coverage", "erase"],
            ["-m", "coverage", "run"],
            ["-m", "coverage", "run"],
            ["-m", "coverage", "report"],
            ["-m", "coverage", "json"],
        ]
        check("coverage sequence", [c[1:4] for c in seen], expected_seq)
        check("coverage gate", "--fail-under=100" in seen[3], True)
        check("coverage json", seen[4][-2:] == ["-o", os.fspath(cov_json)], True)


def _check_post_coverage(check) -> None:
    posted: list[tuple[str, str]] = []
    orig = post_coverage._post
    post_coverage._post = lambda state, desc: posted.append((state, desc))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cov = Path(tmp) / "coverage.json"
            cov.write_text(
                json.dumps({"totals": {"percent_covered": 100.0}}), encoding=UTF8
            )
            missing = Path(tmp) / "missing.json"
            cases = (
                (
                    "with os",
                    ["--coverage-json", str(cov), "--runner-os", "Windows"],
                    ("success", "100.0% line coverage (Windows)"),
                ),
                (
                    "without os",
                    ["--coverage-json", str(cov)],
                    ("success", "100.0% line coverage"),
                ),
                (
                    "missing",
                    ["--coverage-json", str(missing), "--runner-os", "macOS"],
                    ("error", "coverage measurement failed (macOS)"),
                ),
            )
            for label, argv, want in cases:
                posted.clear()
                rc = post_coverage.main(["p", *argv])
                check(f"post {label}", (rc, posted), (0, [want]))
    finally:
        post_coverage._post = orig


def _check_post_aislop(check) -> None:
    posted: list[tuple[str, str, str]] = []
    orig = post_aislop._post
    post_aislop._post = lambda ctx, state, desc: posted.append((ctx, state, desc))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            rep = Path(tmp) / "aislop-report.json"
            payload = {
                "score": 95,
                "summary": {"files": 217},
                "note": "caf\u00e9 \u2713",
            }
            rep.write_text(json.dumps(payload, ensure_ascii=False), encoding=UTF8)
            missing = Path(tmp) / "missing.json"
            score_desc = "score 95/100 over 217 files"
            cases = (
                ("success", rep, "success", ("aislop/score", "success", score_desc)),
                ("failure", rep, "failure", ("aislop/score", "failure", score_desc)),
                (
                    "missing",
                    missing,
                    "failure",
                    ("aislop/score", "error", "aislop report unreadable"),
                ),
            )
            for label, path, state, want in cases:
                posted.clear()
                rc = post_aislop.main(["p", "--report", str(path), "--state", state])
                check(f"post aislop {label}", (rc, posted), (0, [want]))
    finally:
        post_aislop._post = orig


def _check_workflows(check) -> None:
    ci = (ROOT / ".gitea" / "workflows" / "ci.yml").read_text(encoding=UTF8)
    core = _job_block(ci, "test-core")
    check(
        "changes", "runs-on: platform-agnostic-light" in _job_block(ci, "changes"), True
    )
    check("core", "runs-on: platform-agnostic-light" in core, True)
    check("linux", "runs-on: linux-light" in _job_block(ci, "test-linux"), True)
    check("windows", "runs-on: windows-latest" in _job_block(ci, "test-windows"), True)
    no_switch = all(v not in core for v in ("LINUX_CI", "WINDOWS_CI", "MACOS_CI"))
    check("core no OS switch", no_switch, True)

    nightly = (ROOT / ".gitea" / "workflows" / "nightly.yml").read_text(encoding=UTF8)
    on_part = nightly.split("jobs:", 1)[0]
    check("nightly schedule", "schedule:" in on_part, True)
    check("nightly dispatch", "workflow_dispatch:" in on_part, True)
    check("nightly no PR", "pull_request" not in on_part, True)
    check(
        "nightly no push", re.search(r"^\s+push:", on_part, re.MULTILINE) is None, True
    )
    mac_block = _job_block(nightly, "nightly-macos")
    check("nightly-macos opt-in", "vars.MACOS_CI == 'on'" in mac_block, True)

    aislop_wf = (ROOT / ".gitea" / "workflows" / "aislop.yml").read_text(encoding=UTF8)
    aislop_on, gate = (
        aislop_wf.split("jobs:", 1)[0],
        _job_block(aislop_wf, "quality-gate"),
    )
    choices = ("workflow_dispatch:", "ubuntu-latest", "windows-latest", "macos-latest")
    check("aislop dispatch choices", all(c in aislop_on for c in choices), True)
    required = (
        "runs-on: ${{ inputs.runner || 'platform-agnostic-light' }}",
        "uses: https://gitea.fleet.sticktoitive.net/schoen/schoen-lab/.gitea/actions/run-aislop@main",
        "require-tools: ruff",
        "f<20",
        "if: always() && runner.os != 'Windows'",
        "python3 ci/post-aislop-status.py",
        "if: always() && runner.os == 'Windows'",
        "python ci/post-aislop-status.py",
    )
    check("aislop gate contracts", [r for r in required if r not in gate], [])
    forbidden = ("pnpm", "npx", "git clone", "PNPM_STORE_DIR")
    check("aislop no source build", [f for f in forbidden if f in gate], [])
    gate_expr = "steps.scan.outcome == 'success' && steps.sanity.outcome == 'success'"
    check("aislop gate state", gate.count(gate_expr), 2)


def main() -> int:
    failures: list[str] = []

    def check(label: str, actual, expected) -> None:
        if actual != expected:
            failures.append(f"{label}: expected {expected!r}, got {actual!r}")

    _check_selection(check)
    _check_execution(check)
    _check_post_coverage(check)
    _check_post_aislop(check)
    _check_workflows(check)

    if failures:
        print("\n".join(failures))
        return 1
    print("verify_ci_verify_runner: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

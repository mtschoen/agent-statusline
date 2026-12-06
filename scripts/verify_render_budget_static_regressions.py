"""Regression checks for the render-budget static scanner itself.

Run from anywhere; imports from the sibling scanner by path and builds every
source fixture in a temporary directory.
"""

import os
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import verify_render_budget_static as scanner


def _write(path, text):
    with open(path, "w", encoding=scanner._TEXT_ENCODING) as source_file:
        source_file.write(text)


def _check_missing_allowed_import(failures):
    client_path = os.path.join(scanner._REPO, "statusline_client.py")
    with open(client_path, encoding=scanner._TEXT_ENCODING) as source_file:
        source = source_file.read()
    import_line = "    import statusline_client_support\n"
    if source.count(import_line) != 1:
        failures.append(
            "statusline_client.py must contain one lazy support import fixture"
        )
        return
    with tempfile.TemporaryDirectory() as temporary_directory:
        fixture_path = os.path.join(temporary_directory, "statusline_client.py")
        _write(fixture_path, source.replace(import_line, ""))
        saved_allowed_imports = scanner._ALLOWED_IMPORTS
        scanner._ALLOWED_IMPORTS = {
            fixture_path: ("statusline_client_support", "_support")
        }
        try:
            scanner_failures = []
            scanner.check_client_is_import_free(scanner_failures)
        finally:
            scanner._ALLOWED_IMPORTS = saved_allowed_imports
    expected = (
        "statusline_client.py: statusline_client_support inside _support()"
        " appears 0 times, expected exactly 1"
    )
    if expected not in scanner_failures:
        failures.append(
            f"missing lazy support import was not rejected: {scanner_failures!r}"
        )


def _check_async_timeout_default(failures):
    source = """async def run_command(timeout=3.0):
    return timeout
"""
    with tempfile.TemporaryDirectory() as temporary_directory:
        fixture_path = os.path.join(temporary_directory, "async_wrapper.py")
        _write(fixture_path, source)
        violations = list(scanner._subprocess_timeout_violations(fixture_path))
    expected = (
        1,
        "run_command() defaults timeout=Constant(value=3.0) (must be numeric <= 2.0)",
    )
    if expected not in violations:
        failures.append(f"async timeout default was not rejected: {violations!r}")


_EXEMPT_FUNCTION = "_walk_pace_hourly"
_EXEMPT_CONSTANT = "_BACKGROUND_WALK_TIMEOUT_SECONDS"


def _timeout_violations_for(source, function=_EXEMPT_FUNCTION):
    """Scan `source` (a module calling a walker wrapper from `function` with
    the exempt constant as its timeout) while it is registered as the one
    exempt call site, and return the violations."""
    with tempfile.TemporaryDirectory() as temporary_directory:
        fixture_path = os.path.join(temporary_directory, "pace.py")
        _write(fixture_path, source.replace("FUNCTION", function))
        saved = scanner.exemptions.BACKGROUND_TIMEOUT_EXEMPTIONS
        key = (scanner._relative_key(fixture_path), _EXEMPT_FUNCTION, _EXEMPT_CONSTANT)
        scanner.exemptions.BACKGROUND_TIMEOUT_EXEMPTIONS = {key: 30.0}
        try:
            return list(scanner._subprocess_timeout_violations(fixture_path))
        finally:
            scanner.exemptions.BACKGROUND_TIMEOUT_EXEMPTIONS = saved


def _exempt_source(seconds):
    return f"""_BACKGROUND_WALK_TIMEOUT_SECONDS = {seconds}


def FUNCTION():
    return walker("pace-hourly", timeout=_BACKGROUND_WALK_TIMEOUT_SECONDS)
"""


def _check_background_timeout_exemption(failures):
    """The exempt call site may pass up to its 30 s ceiling and no more; the
    same constant from any other function, or any other module constant over
    2 s, is still rejected."""
    allowed = _timeout_violations_for(_exempt_source(30.0))
    if allowed:
        failures.append(f"exempt call site at 30 s was rejected: {allowed!r}")
    above = _timeout_violations_for(_exempt_source(31.0))
    if above != [(5, "call passes timeout=31.0 > 30.0")]:
        failures.append(f"exempt call site above 30 s: {above!r}")
    elsewhere = _timeout_violations_for(_exempt_source(30.0), "_other_walk")
    if elsewhere != [(5, "call passes timeout=30.0 > 2.0")]:
        failures.append(f"exemption leaked to another call site: {elsewhere!r}")
    other_constant = _timeout_violations_for(
        "_SLOW = 5.0\n\n\ndef FUNCTION():\n    return walker(timeout=_SLOW)\n"
    )
    if other_constant != [(5, "call passes timeout=5.0 > 2.0")]:
        failures.append(f"a named constant over 2 s slipped past: {other_constant!r}")


def _check_exempt_function_stays_in_the_pool(failures):
    """The exempt walk may be called only from its pool refresher, and the
    refresher only through the worker pool's dispatch table."""
    source = """def refresh_pace_hourly_cache(key):
    hourly = _walk_pace_hourly(key)
    return hourly or []


def render():
    _walk_pace_hourly(1)
    return refresh_pace_hourly_cache(1)


unrelated()
"""
    with tempfile.TemporaryDirectory() as temporary_directory:
        fixture_path = os.path.join(temporary_directory, "render.py")
        _write(fixture_path, source)
        with patch.object(
            scanner.exemptions,
            "enclosing_function_name",
            wraps=scanner.exemptions.enclosing_function_name,
        ) as enclosing_function:
            violations = list(scanner._pool_only_call_violations(fixture_path))
        if enclosing_function.call_count != 2:
            failures.append(
                "only calls to the exempt walk need enclosing-function lookups;"
                f" got {enclosing_function.call_count} lookups"
            )
    expected = [
        (7, "_walk_pace_hourly() called outside refresh_pace_hourly_cache()"),
        (8, "refresh_pace_hourly_cache() called directly; only the worker pool may"),
    ]
    if sorted(violations) != expected:
        failures.append(f"pool-only calls not enforced: {violations!r}")


def main():
    failures = []
    _check_missing_allowed_import(failures)
    _check_async_timeout_default(failures)
    _check_background_timeout_exemption(failures)
    _check_exempt_function_stays_in_the_pool(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        raise SystemExit(1)
    print("OK: render-budget static scanner regressions")


if __name__ == "__main__":
    main()

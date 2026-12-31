"""Verify how often server_render.write_last_render replaces the client's
fallback file.

The render text differs on nearly every render (spinner, timing suffix) and
the client accepts a fallback file for 30 seconds, so rewriting it on each
render only creates files. The clock and the file's mtime are both pinned.

Run from anywhere; imports from agent-statusline by path.
"""

import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from statusline_client import FALLBACK_MAXIMUM_AGE_SECONDS
from statusline_lib.server_render import (
    LAST_RENDER_REWRITE_SECONDS,
    last_render_path,
    write_last_render,
)

_ENCODING = "utf-8"
_SESSION_ID = "fallback-file-session"
_NOW = 1_000_000.0


def check_the_file_is_rewritten_only_once_it_ages(failures):
    # A negative age is a stamp from the future: the clock moved, so write.
    cases = (
        ("a young file is left alone", 3.0, "first"),
        ("an aged file is replaced", LAST_RENDER_REWRITE_SECONDS + 1, "next"),
        ("a future stamp is replaced", -60.0, "next"),
    )
    for description, age, expected in cases:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch("time.time", lambda: _NOW),
        ):
            write_last_render(_SESSION_ID, "first", tmp)
            path = last_render_path(_SESSION_ID, tmp)
            os.utime(path, (_NOW - age, _NOW - age))
            write_last_render(_SESSION_ID, "next", tmp)
            with open(path, encoding=_ENCODING) as handle:
                recorded = handle.read()
        if recorded != expected:
            failures.append(f"{description}: expected {expected!r}, got {recorded!r}")


def check_the_client_still_accepts_the_oldest_file(failures):
    if LAST_RENDER_REWRITE_SECONDS >= FALLBACK_MAXIMUM_AGE_SECONDS:
        failures.append("the rewrite interval must stay under the client's age limit")


def main():
    failures = []
    check_the_file_is_rewritten_only_once_it_ages(failures)
    check_the_client_still_accepts_the_oldest_file(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: the client fallback file is rewritten at most once per interval")


if __name__ == "__main__":
    main()

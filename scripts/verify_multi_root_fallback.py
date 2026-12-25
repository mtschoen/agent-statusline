"""Stand-alone verifier for statusline_lib._walker_root_list and
_walk_pace_hourly multi-root behavior.

Run:
    python scripts/verify_multi_root_fallback.py

Builds a tmp filesystem layout, points HOME at it, asserts both the default
and an extra root resolve and reach the faked `agent-walker pace-hourly` call
(plus the Antigravity brain directory under a quota pool). Cleans up on exit
even on failure.
"""

import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)


def main():
    tmp = tempfile.mkdtemp(prefix="walker-fallback-test-")
    old_home = os.environ.get("HOME")
    old_userprofile = os.environ.get("USERPROFILE")
    old_config_directory = os.environ.pop("CLAUDE_CONFIG_DIR", None)
    pace_module = None
    original_now_unix = None
    try:
        os.environ["HOME"] = tmp
        os.environ["USERPROFILE"] = tmp

        default_root = os.path.join(tmp, ".claude", "projects")
        extra_root = os.path.join(tmp, "extra-projects")

        os.makedirs(os.path.join(default_root, "slug-default"))
        os.makedirs(os.path.join(extra_root, "slug-extra"))

        config_path = os.path.join(tmp, ".claude", "walker-roots.json")
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump({"extra_roots": [extra_root]}, f)

        # Reload the package so module-level path constants pick up the
        # patched HOME/USERPROFILE set above.
        for mod_name in list(sys.modules):
            if mod_name == "statusline_lib" or mod_name.startswith("statusline_lib."):
                del sys.modules[mod_name]
        import statusline_lib
        import statusline_lib.agy_transcript as agy_transcript
        import statusline_lib.pace as pace_module

        roots = statusline_lib._walker_root_list()
        assert os.path.realpath(default_root) in roots, f"default root missing: {roots}"
        assert os.path.realpath(extra_root) in roots, f"extra root missing: {roots}"

        # The Antigravity CLI brain exists under HOME; the legacy
        # ~/.gemini/antigravity/brain does not, so only the first is found.
        brain = os.path.join(tmp, ".gemini", "antigravity-cli", "brain")
        os.makedirs(brain)
        brains = agy_transcript.antigravity_brain_roots()
        assert brains == [os.path.realpath(brain)], f"brain roots: {brains}"

        win_start = 1_780_000_000.0
        original_now_unix = pace_module._now_unix
        original_subcommand = pace_module._walker_subcommand
        pace_module._now_unix = lambda: win_start + 3600
        calls = []

        def fake_subcommand(subcommand, *args, timeout=2):
            calls.append((subcommand, *args))
            return {"hourly": [25.0, 25.0], "buckets": 2}

        pace_module._walker_subcommand = fake_subcommand
        try:
            hourly = pace_module._walk_pace_hourly(win_start)
            pooled = pace_module._walk_pace_hourly(win_start, "gemini")
        finally:
            pace_module._walker_subcommand = original_subcommand

        prefix = (
            "pace-hourly",
            "--win-start",
            repr(win_start),
            "--now",
            repr(win_start + 3600),
            "--projects-root",
            os.path.realpath(default_root),
            "--extra-projects-root",
            os.path.realpath(extra_root),
        )
        expected_calls = [
            (*prefix, "--no-config"),
            (
                *prefix,
                "--extra-projects-root",
                os.path.realpath(brain),
                "--no-config",
                "--pool",
                "gemini",
            ),
        ]
        assert calls == expected_calls, f"walker argv: {calls}"
        assert hourly is not None and hourly == pooled == [25.0, 25.0], (
            f"hourly: {hourly} / {pooled}"
        )
        print(
            f"OK: both roots reach pace-hourly, the brain joins under a pool;"
            f" {len(hourly)} hourly bucket(s)"
        )
    finally:
        if old_config_directory is not None:
            os.environ["CLAUDE_CONFIG_DIR"] = old_config_directory
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
        if old_userprofile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = old_userprofile
        if pace_module is not None and original_now_unix is not None:
            pace_module._now_unix = original_now_unix
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()

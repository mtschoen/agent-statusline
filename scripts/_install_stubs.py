"""Shared fixtures for the installer verify scripts: an isolated HOME and a
stub for the Claude Code agent row mod registration, so no check ever runs the
real `claude` binary against the developer's real config."""

import contextlib
import os
import tempfile

import installer as install


@contextlib.contextmanager
def fake_home():
    """Point os.path.expanduser at an isolated temp HOME so a smoke test
    never touches the real ~/.claude or ~/.gemini. CLAUDE_CONFIG_DIR is
    unset inside the block: the installer honors it, so an inherited value
    would redirect the Claude settings away from the temp HOME."""
    saved_config_directory = os.environ.pop("CLAUDE_CONFIG_DIR", None)
    with tempfile.TemporaryDirectory(prefix="statusline-fake-home-") as home:
        real_expanduser = os.path.expanduser

        def fake_expanduser(path):
            if path == "~" or path.startswith(("~/", "~\\")):
                return home + path[1:]
            return real_expanduser(path)

        os.path.expanduser = fake_expanduser
        try:
            yield home
        finally:
            os.path.expanduser = real_expanduser
            if saved_config_directory is not None:
                os.environ["CLAUDE_CONFIG_DIR"] = saved_config_directory


@contextlib.contextmanager
def registration(result):
    """Replace install.register_agent_row_mod with a stub returning `result`."""
    original = install.register_agent_row_mod

    def stub(repository_root, *, dry_run, **_unused):
        return result

    install.register_agent_row_mod = stub
    try:
        yield
    finally:
        install.register_agent_row_mod = original

"""Generic JSON settings-file I/O: load-with-defaults and atomic write.

Shared by every installer that reads a possibly-missing/malformed JSON
settings object and writes it back without a partial-write window (Claude
Code, Antigravity CLI, and Qwen Code settings.json all use this shape). Codex
uses TOML, so its parsing and merging live separately in install.py, but its
file writes go through the shared `atomic_write_text` here.
"""

import contextlib
import json
import os
import uuid


def load_settings(path):
    """Return parsed dict from `path`, {} if missing/empty, or raise."""
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    if not text:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(
            f"{path} is not a JSON object (top-level type: {type(data).__name__})"
        )
    return data


def atomic_write_text(path, text):
    """Write `text` to `path` through an exclusively created, uniquely named
    temp file beside it, then atomically replace. Only the file created here is
    ever removed, so an unrelated sibling (even one named `<path>.tmp`) is left
    alone.

    The stage is created like any new file (0o666 under the process umask and
    any default ACL of its directory) and replaces the destination, so the
    result has the same access as a plain open-and-replace write: no mode, ACL
    or owner of an existing destination is carried over. A failed write
    removes its stage on a best-effort basis and re-raises the original
    error."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary_path = os.path.join(
        directory or os.curdir, f"{os.path.basename(path)}.{uuid.uuid4().hex}.tmp"
    )
    descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary_path)
        raise


def atomic_write_settings(path, data):
    """Write `data` to `path` as indented JSON via a same-directory temp file
    + rename, so a crash mid-write never leaves a truncated settings file."""
    atomic_write_text(path, json.dumps(data, indent=2) + "\n")

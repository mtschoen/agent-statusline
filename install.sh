#!/usr/bin/env bash
# Install statusline hooks/settings for the selected platform.
# Re-run any time -- it preserves unrelated existing keys.
set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "agent-statusline: no python3 or python on PATH. Install Python 3.9 or newer." >&2
  exit 1
fi
exec "$PY" "$SCRIPT_DIR/install.py" --repo "$SCRIPT_DIR" "$@"

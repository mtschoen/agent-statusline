#!/usr/bin/env bash
# Thin shim: forward stdin to kimi_statusline.py. All logic lives there.
DIR="$(dirname "$0")"
export STATUSLINE_PLATFORM="${STATUSLINE_PLATFORM:-kimi}"
# shellcheck source=interpreter-probe.sh disable=SC1091
source "$DIR/interpreter-probe.sh"
# A status line shows stdout only, and goes blank on a non-zero exit.
[ -n "$PY" ] || { echo "$PY_MISSING"; exit 0; }
exec $PY "$DIR/kimi_statusline.py" "$@"

#!/usr/bin/env bash
# Thin shim: forward stdin to statusline.py. All logic lives there.
DIR="$(dirname "$0")"
# shellcheck source=interpreter-probe.sh disable=SC1091
source "$DIR/interpreter-probe.sh"
# A status line shows stdout only, and goes blank on a non-zero exit.
[ -n "$PY" ] || { echo "$PY_MISSING"; exit 0; }
exec $PY "$DIR/statusline.py" "$@"

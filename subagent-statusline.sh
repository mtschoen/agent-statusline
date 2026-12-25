#!/usr/bin/env bash
# Thin shim: forward stdin to subagent_statusline.py. All logic lives there.
DIR="$(dirname "$0")"
# shellcheck source=interpreter-probe.sh disable=SC1091
source "$DIR/interpreter-probe.sh"
# The panel reads JSON rows, so a text line would be dropped: exit non-zero and
# leave the default rows. The main status line shows the same message.
[ -n "$PY" ] || { echo "$PY_MISSING" >&2; exit 1; }
exec $PY "$DIR/subagent_statusline.py" "$@"

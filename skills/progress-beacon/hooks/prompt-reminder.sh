#!/usr/bin/env bash
# UserPromptSubmit hook: inject a brief reminder of progress-beacon trigger
# criteria into the agent's context. Fires once per owner prompt, before the
# agent starts any tool calls - the strongest moment to influence first-action
# behavior.
#
# Conditional: skip injection when the prompt is harness-generated rather than
# typed by the owner. Claude Code fires UserPromptSubmit for Monitor and
# background task notifications (prompt starts with "<task-notification>") and
# for teammate messages (prompt starts with "Another Claude session sent a
# message:"); both are matched as fixed prefixes after leading whitespace.
# Also skip injection if the session already has a non-end beacon (skill is
# firing - no need to remind). Always inject if no beacon yet, or if the
# latest beacon is kind=end (turn boundary; next prompt may be a fresh
# non-trivial turn).
set -euo pipefail

input="$(cat)"
session_id="$(printf '%s' "$input" | jq -r '.session_id // empty')"
if [[ -z "$session_id" || ! "$session_id" =~ ^[a-zA-Z0-9_-]+$ ]]; then
    echo '{}'
    exit 0
fi

prompt="$(printf '%s' "$input" | jq -r '.prompt // empty')"
prompt="${prompt#"${prompt%%[![:space:]]*}"}"
if [[ "$prompt" == '<task-notification>'* || "$prompt" == 'Another Claude session sent a message:'* ]]; then
    echo '{}'
    exit 0
fi

# The lookup has a two-second TERM deadline. A walker that ignores TERM can
# still block until the harness's own limit. Only a successful lookup's stdout
# is parsed; a timeout, an error, or a missing GNU-compatible `timeout` all
# mean "no beacon known", which reminds. Check the version text: Windows'
# timeout.exe can exit zero while rejecting GNU options.
walker_out=""
if timeout_version="$(timeout --version 2>/dev/null)" && [[ "$timeout_version" == *'GNU coreutils'* ]]; then
    walker_out="$(timeout 2 agent-walker beacons-latest --session-id "$session_id" 2>/dev/null)" || walker_out=""
fi
beacon_kind=""
if [[ -n "$walker_out" ]]; then
    beacon_kind="$(printf '%s' "$walker_out" | jq -r '.beacon.kind // empty')"
fi

# If a live (non-end) beacon already exists, the agent is already pacing -
# don't add noise.
if [[ "$beacon_kind" == "begin" || "$beacon_kind" == "report" ]]; then
    echo '{}'
    exit 0
fi

reminder="progress-beacon reminder: if this turn is non-trivial (multi-file edits, multi-step research, dispatching subagents, or >2 minutes wall-clock), your FIRST substantive action MUST be emitting a <progress-beacon> {\"kind\": \"begin\", \"eta_seconds\": N, \"summary\": \"...\"} block in your assistant message text. Periodic 'report' beacons during work; 'end' beacon when finished. Trivial turns (one-line answers, single-file lookups, simple Q&A) skip the beacon entirely."

jq -n --arg msg "$reminder" '{
    hookSpecificOutput: {
        hookEventName: "UserPromptSubmit",
        additionalContext: $msg
    }
}'

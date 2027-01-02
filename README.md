# agent-statusline

https://github.com/mtschoen/agent-statusline

A multi-line [Claude Code](https://claude.com/claude-code) statusline showing
context, session-wide cache hit %, 5-hour and weekly rate-limit usage with
pace projection, total session cost, a live `$/min` burn rate, and (when a
[progress-beacon](skills/progress-beacon/SKILL.md)
is active) a live ETA for the current turn - all colored by configurable
thresholds. A retired, unmaintained Pi extension port lives under
`pi-extension/` (kept in tree for reference).

What it looks like at a typical terminal width (compact auto-shedding has
dropped the widest embellishments so the line fits):

![statusline example](docs/example.svg)

On a wide terminal everything renders: the four-component cost breakdown
(`input / read / write / output`, each with its cumulative `$`), the TTL
eviction counter, the quota pace numbers, the target-rate arrow with the
pace needle, the subagent cost split, and the diffstat. Shown zoomed out so
the colors read at a glance - click for full size:

![full-width statusline example](docs/example-full.svg)

The same full-width render as text:

```
⠹ [my-laptop] ~/projects/example-app (feature/example:3f2c9a1) [a1da9354] 12 turns Investigating the flaky test
opus4.8[1m] | 183.7K / 1.00M (18.0%) | 12.1K ($0.06) / 15.41M ($1.54) / 207.4K ($1.29) / 48.2K ($1.21) / 99% hit | ⚠ TTL:1 (~$0.31) | 5h: 6% +0.4h wk: 21% +9.7h | $1.02/min →$1.35 ↓ | $15.48 ($4.82~ sub) | last $1.23 | +543/-113
⏳ 1h02m · 27m api  ·  ⏱ turn 14:32 (8m) · step 14:38 (2m) · ~5m · resolving merge conflict  ·  ~17m calibrated (3.5×)
# API-key session (no rate_limits), STATUSLINE_DAILY_BUDGET=100:
opus4.8[1m] | 183.7K / 1.00M (18.0%) | 15.41M / 207.4K / 99% hit | day: 47% | $1.02/min↓ | $10.66 | +543/-113
● opus4.8 reviewing diff      | 215.4K / 1.00M (21.5%) | 4.21M / 89.3K / 97% hit | $4.82 | 1m23s
✓ sonnet4.6 exploring config  | 18.4K  / 200K  ( 9.2%) | 87.3K / 4.2K  / 95% hit | $0.21
● haiku4.5 running tests       | 5.1K   / 200K  ( 2.6%) | 18.9K / 1.1K  / 84% hit | $0.04 | 8s
```

## What you see

**Line 1** - a render-tick spinner, hostname (muted mauve), the session's
launch directory (`workspace.project_dir`) as a stable anchor - and, when the
session has `cd`'d elsewhere, the current directory appended after it in
desaturated-teal `[brackets]` (so the home stays the visual anchor while the
move reads as secondary): a `./`-prefixed path relative to home when the move
stayed nested inside it, or the absolute path when it broke out above home or
onto another drive, an
optional red `[N sessions]` warning when two or more interactive
Claude Code sessions are running in this cwd, the git ref as `branch:hash`
(the short commit hash tinted tan so it reads apart from the branch), a short
`[session-id]` badge (first hex group of the session UUID, steel blue - handy
for matching a statusline to its transcript file), a muted turn counter
(`N turns`, one per typed user prompt in the session transcript; falls back to
`N steps` from the deduped assistant-turn count when the transcript carries no
user entries at all, e.g. a piped/headless session), and the session title.
The spinner advances on every render, so a frozen glyph means the statusline
subprocess has stopped being invoked. An orange `LOCAL` tag appears before the
hostname when `CLAUDE_LOCAL_MODE=1` is set or `~/.claude/.local-mode` exists.
Multi-session detection enumerates supported `claude`, `qwen`, `kimi`, and `agy`
runtime processes whose cwd matches,
excluding `-p` headless subagents plus anything that fails a process-tree
test: descendants of another agent runtime (helpers, update checks,
spawned agent runtimes) and orphans whose launching shell is dead are never
counted, so only shell-launched interactive sessions trigger the warning,
and it clears the moment the other session exits. Requires `psutil`; without
it the badge stays off entirely (see [Requirements](#requirements)). When Claude Code supplies a
`session_name` (its auto-generated title for the session) and there's room
for it within `$COLUMNS`, it's appended in muted grey after the badges -
dropped first if the terminal is too narrow, so it never pushes the path off
screen. The session-id badge and turn counter, by contrast, are tiny and
always shown.

**Line 2** - pipe-separated metrics with no inline labels (colors carry the
identity); fields are omitted when their data isn't available:

- **Model** - the active model family as a colored badge, e.g. `opus4.8[1m]` or
  `gemini4-carbon (High)` (magenta Opus, cyan Sonnet, blue Haiku, green Fable,
  orchid/violet/cyan/yellow Gemini 4 `carbon`/`neon`/`argon`/`hydrogen`, sky-blue
  Antigravity `orchestrator-*`, yellow Gemini Flash, magenta Gemini Pro, bright
  green Gemini fallback, bright cyan Qwen Coder, bright blue Qwen fallback). An unrecognized family
  falls back to the payload's human-readable name (e.g. `Fable 5`), or the raw
  id sans `claude-` prefix when none is given - a mauve `?` only when there's
  nothing else to show. The version is included when the id carries one, and
  the `[1m]` suffix marks the 1M-context runtime tier. Same badge
  the per-agent rows use, so the main line and the agent panel read
  consistently.
- **Context** - `tokens / window (used %)`, e.g. `183.7K / 1.00M (18.0%)`.
  Numerator and percent share the threshold color; denominator is mauve.
- **Cache** - the per-token cost breakdown. Its essential core is
  `reads ($R) / writes ($W) / hit %`, e.g.
  `15.41M ($1.54) / 207.4K ($1.29) / 99% hit` - reads teal, writes orange,
  hit % threshold-colored. On a wide enough terminal this expands to the full
  **four-component** form
  `input ($I) / read ($R) / write ($W) / output ($O) / hit %`, e.g.
  `12.1K ($0.06) / 15.41M ($1.54) / 207.4K ($1.29) / 48.2K ($1.21) / 99% hit`:
  the **input** figure (steel blue) is fresh full-price input tokens and the
  **output** figure (violet) is generated output - the two components the cache
  pair alone omits, so all four together sum to the session token cost. Input
  and output are the first fields to shed under width pressure (see
  [Compact mode](#compact-mode)), leaving the read/write/hit% core. All of it is
  summed across the session transcript and any subagent transcripts (Claude
  Code's stdin payload only carries per-turn cache data, so the script walks the
  JSONL files to get a session-wide number). Each token count is followed by its
  cumulative session cost in parentheses, colored to match its figure's identity.
  Costs are model-accurate (summed per turn at each turn's model and request-tier
  rate, including Haiku 5.5's >100k-prompt tier, version-specific cache-read
  multipliers, and subagent transcripts, matching the token totals).
- **TTL evictions** - a loud red `⚠ TTL:N (~$X.XX)` segment, shown only
  when the session had cache evictions. An eviction is a parent-session turn
  after the first that wrote >=1000 cache tokens after an idle gap longer than
  the TTL the previous turn's cache was written with (5m or 1h, read from the
  usage breakdown; with no timestamps nothing counts). Quick rewrites right
  after the prior turn (compaction, tool-reorder busts) are deliberately not
  counted as TTL. `~$X.XX` is the rewrite's write cost at its real TTL
  multiplier (1.25x for 5m, 2x for 1h) minus what a warm read (at the model's
  cache-read multiplier: 0.1x default, 0.05x on Opus 5.5/5.6 and Sonnet
  5.5/5.6, 0.025x on Fable/Mythos 5.1 and 5.2) would have cost. Subagent
  transcripts are excluded.
- **Quota** - labeled `5h:` and `wk:`, your 5-hour and 7-day Claude Code
  rate-limit utilization. Each is followed by a **pace projection** in
  absolute hours: `+0.4h` means you're on track to finish the window with 24
  minutes of compute headroom; `-1.3h` means you're projected to hit the cap
  before the window resets. The pace number turns yellow as a close-call
  warning when the green margin shrinks to within 5% of the window length
  (~15 minutes for the 5h window, ~8.4h for the weekly window). Requires
  Anthropic's `rate_limits` payload field - proxy setups (LiteLLM, gateways)
  typically don't surface it, so these fields silently omit on those
  configurations.

  The 5h projection extrapolates the in-window rate (`util / elapsed`). The
  weekly projection is **two window-local signals**, both computed only from
  the current 7-day window (no cross-week history): the **cumulative pace** -
  `util / elapsed` projected to reset, shown as the `±X.Yh` number - and a
  **current-rate forecast** that re-weights recent in-window burn (a trailing
  24h average of per-hour `$` from local JSONL transcripts, calibrated to %/h
  via the window's own util/$). The `wk:` field shows only the `±X.Yh`
  cumulative-pace number; the current-rate forecast renders as a colored
  **needle** on the **burn rate** field below instead (relocated there so
  the single `$/min` field is the one home for the arrow/glyph): **↑** when your
  current rate is hotter than the cumulative pace (eating into the buffer - slow
  down), **↓** when cooler (banking surplus - go nuts), each colored by its own
  red/yellow/green verdict. When *both* signals land within ±4h of finishing
  exactly at reset (and the window is past its warm-up), the arrow is replaced by
  a green **☯** - you're riding the wave to 100% right at the cutoff. A day-1
  prior shrinks both signals toward "on track" early in the window, so a fresh
  window doesn't read a wild projection off a tiny denominator. The per-hour
  series comes from one call of the native walker,
  `agent-walker pace-hourly`, over the statusline's own walker roots (plus the
  Antigravity brain directories when the window belongs to an Antigravity
  quota pool). There is no Python fallback: without an `agent-walker` that
  supports `pace-hourly`, no fresh hourly series is written. A failed,
  missing, or timed-out call keeps the last good cached series; when the
  cache has no entry yet, the current-rate forecast, weekly exhaustion clock,
  and adaptive burn-rate target are unavailable (leaving the needle and
  exhaustion clock blank and the target at its flat default, while `wk:`
  still renders its cumulative `util / elapsed` delta). The series is cached
  to `~/.claude/.statusline-pace-hourly-cache-v2.json` with a 15s TTL.

  When the provider zeroes a usage counter mid-window while the reset time
  stays the same, pace is measured from the reset (estimated midway between a
  source's last sample before the drop and the sample that shows it), not from
  the window start, and the current-rate calibration counts only post-reset
  spend (the hour straddling the drop is excluded). The
  weekly pool and the Fable pool each keep a small history in
  `~/.claude/.statusline-quota-history.json` (weekly) and
  `~/.claude/.statusline-quota-history-fable.json` (Fable): the window's reset time, the
  highest utilization since the last reset, and the last value each source
  (a session id, or the dashboard for Fable) reported. The first same-window
  reset needs a drop of at least two points in a known source's own value.
  Later drops also require a source already confirmed after the last reset and
  a reading at least two points below the pool high-water mark. Until a stale
  or new session changes its reading, it shows the raw weekly percentage but
  no weekly forecast or adaptive burn target. Only a later future deadline
  starts a new history; earlier or already-past deadlines are ignored. Fable
  caches its displayed percentage and pace start together.

  A quota dashboard that sends `usage_starts` on the Fable row supplies the
  Fable pace start itself: an empty value means "measure from the window
  start", and the local Fable history and `quota-reset ... fable` are not
  consulted. Local Fable detection applies to a dashboard without that key.

  Detection is per machine, so a host with no live session at the drop keeps
  measuring from the window start. Repair it with
  `python3 statusline_ctl.py quota-reset set <weekly|fable> <time>` (unix
  seconds, or ISO 8601 with an offset) or `quota-reset clear <weekly|fable>`
  (Windows: `python`).
  As after a detected drop, a session shows weekly pace again once its reading
  changes; the Fable field follows at its next quota refresh.

  The current rate comes from a named estimator. The default is
  `trailing_hours`, the mean burn over the trailing 24 hours of the window, and
  `ewma` ships as a second implementation. The estimator contract is documented
  in the `statusline_lib/project.py` module docstring.
- **Quota sample log** - side effect, no display. A render hands its
  `rate_limits` snapshot to the logger, which samples each due window whose
  `used_percentage` is numeric (`five_hour`, `seven_day`, and any other window
  present) and records a missing `resets_at` as `null`. Samples go to
  `<app dir>/.statusline-utilization-samples.jsonl` (`~/.claude` by default),
  so pace estimators can later be scored against the real quota. In the
  resident server the file I/O runs on the worker pool, not on the receive
  loop (the one exception is reporting an unexpected capture failure to the
  error log): the newest snapshot waits in one pending slot (a newer one replaces an
  unprocessed older one) and keeps its render timestamp; a sample still pending
  when the server exits may be dropped. A render without the server logs
  inline. One JSON line per sample: `sampled_at_unix`, `sampled_at` (UTC ISO 8601), `host`, `window`,
  `used_percentage` (a finite number, as received) and `resets_at`. A finite
  number or string `resets_at` is kept as received; a missing, non-finite
  or other wrong-typed one (bool, list, object) is recorded as `null`. A window
  is due once per clock hour and whenever its normalized `resets_at` changes
  (so a change between two `null`-recorded values does not force a repeat
  sample). A throttle state file that is not strict JSON, or an entry in it
  that is malformed, is discarded and the next append rewrites clean state.
  Throttling is best
  effort: overlapping renders can read the same `.statusline-utilization-state.json`
  and append duplicate samples. At 24 samples per window per day, allow about
  4-5 KB per window before resets or duplicates; the file is never rotated.
  Each batch starts on a new line so a partial write cannot swallow the next
  batch's first sample. Readers must skip blank and malformed lines. A short
  write leaves the affected windows due for the next render. Failures
  never affect the render and are reported to `.statusline-error.log` when
  that sink is writable. Turn it off with
  `python3 statusline_ctl.py set utilization-log off`
  (`STATUSLINE_UTILIZATION_LOG=0`; Windows: `python`).
- **Fable quota** - labeled `fable:`, the Anthropic Fable weekly quota pool
  utilization and pace projection (`fable: P% ±Hh`) exposed by the fleet quota
  dashboard. Claude Code's stdin payload already carries the `default` pool's
  own windows for free as its `rate_limits` object; a worker-pool job pushes
  that alongside the request (`POST
  http://<dashboard-host>:8001/api/quota/observed`), which folds it into the
  dashboard's cached `default` pool and returns the current report in the
  same round trip -- one request both feeds and reads. The `fable` pool is
  scoped separately and never present in `rate_limits`, so the request still
  has to happen to read it. A dashboard that predates the observed route
  (404/405) falls back to the legacy `GET /api/quota/providers` route. Sourced
  via a stale-while-revalidate cache with a 300s (5 minute) TTL, refreshed by
  a job on the server's worker pool so the render never blocks on network
  calls. The configured fleet primary is queried first, unless the shared
  fleet `service-status.json` says it is offline. A connect failure records
  a short-lived caller outage in that report and sends the refresh to the
  local dashboard from `onboard.toml` (default `http://127.0.0.1:8001`).
  Slow or invalid primary responses keep the last good cached reading.
  During local polling the statusline shows `(local since <time>)`, including
  in compact mode, and can show `fable: local` before local quota is available.
  A successful primary reading clears the label. A configured loopback host
  is queried directly, and can report its own fallback status. Disable the
  field with `STATUSLINE_FABLE_QUOTA=off` or `STATUSLINE_FABLE_QUOTA_HOST=off`.
  Claude Code shows the subscription-scoped field for sessions carrying
  `rate_limits`; Qwen and Kimi can display the same configured Fable field.
  Antigravity never displays this Anthropic pool.
  **The host has no default and must be configured** --
  `STATUSLINE_FABLE_QUOTA_HOST=<host[:port]>`, port 8001 if omitted. Unset means
  the field is off and no request is made. This is deliberate: a baked-in
  default was one fleet's own hostname, so every unconfigured machine silently
  issued HTTP requests to that box and rendered its quota figure.
- **Burn rate** - a live `$/min` spend rate over the trailing 5 minutes,
  aggregated across **all** local sessions (cross-machine, via the same walker
  roots the pace walk uses). Funny-money units, like the cost field. It is the
  single home for the pace **needle** (`↑`/`↓`/`☯`): on a subscription the needle
  is the weekly rate-limit forecast (relocated off `wk:`, which keeps its `+Hh`
  cumulative number); on an API-key session with `STATUSLINE_DAILY_BUDGET` set it
  is a burst-robust 24h integral - `↓` when your trailing-24h spend is under the
  daily budget, `↑` when over (red past 1.5x), `☯` when within 5% of it. The rate
  number is neutral grey; the needle carries the verdict color. The 5-min number
  and the 24h needle describe different timescales by design, so they can briefly
  disagree on bursty days.
- **Daily budget (API-key only)** - when there is no `rate_limits` payload and
  `STATUSLINE_DAILY_BUDGET` (funny-money dollars/day) is set, a `day: NN%` field
  shows spend since local midnight as a fraction of the budget. The midnight
  boundary only defines "today" - there is no deadline or projection. This is
  **cross-session today** (every session since midnight), a deliberately different
  scope from the per-session cost figure.
- **Cost** - session spend. Rendered `$total ($sub~ sub)` when subagents ran,
  else just `$total`. The total is the harness's authoritative
  `cost.total_cost_usd` (matches `/usage`), which already includes subagent
  spend. `($sub~ sub)` is our own formula's estimate of the part of that total
  the subagents account for, walked from the agent transcripts; it is a share
  of the total, never added to it, and never shown larger than it: when our
  formula prices the whole session above the harness total (a price row gone
  stale), the share is our formula's subagent fraction of the harness total,
  not its raw dollars. The trailing `~` is the estimate marker,
  grey when our formula's whole-session figure tracks the harness and tinted
  by drift direction/severity otherwise. With subagents the total carries its
  own higher color bands (see table).
- **Last turn cost** - muted grey `last $X.XX` showing the latest parent turn's
  cost (one typed user prompt plus all parent assistant API calls until the next
  typed prompt, excluding subagent transcripts). Holds the previous turn's cost
  while a newly typed prompt has not yet produced a billable response, and falls
  back to the single most recent parent assistant step on headless transcripts
  with no user prompts (matching the line-1 `N steps` fallback). Omitted when
  zero or absent.
- **Lines** - a `+A/-B` session diffstat (green added, red removed) straight
  from the payload's `cost.total_lines_added` / `total_lines_removed`, e.g.
  `+543/-113`. Counts use the same thousands-compaction as the token figures
  (`+1.2K/-340`). It's a productivity signal, not money, so unlike the cost
  fields it **survives `STATUSLINE_HIDE_COST`**; it's gated only by width
  (drops fairly early in compact mode). Omitted until something has changed.

**Line 3** - the Remote Control indicator, then session timing, the
weekly-quota exhaustion clock (only past 90%), and the live turn beacon. The
indicator is always there, so line 3 always shows for Claude Code sessions
(Antigravity CLI has no indicator). The other parts may be absent: the timing
shows whenever the payload carries durations (almost always), the exhaustion
clock only when the weekly quota is over 90% _and_ projected to run out before
reset, the beacon only while a turn is in flight. Example:

```
● rc  ·  ⏳ 1h02m · 27m api  ·  ⏱ turn 14:32 (8m) · step 14:38 (2m) · ~5m · resolving merge conflict  ·  ~17m calibrated (3.5×)
```

- **Remote Control** (`● rc` / `○ rc`) - a green filled dot while the session
  has an active Remote Control connection, a ghosted hollow one otherwise,
  including while it is still connecting. The source is
  `CLAUDE_CODE_BRIDGE_SESSION_ID`, which Claude Code
  [documents](https://code.claude.com/docs/en/env-vars) as set only during a
  connection (v2.1.199+); the status line input JSON has no such field. The
  documentation names Bash and hook subprocesses only: that the status line
  command gets the variable too was observed on 2.1.357 and may change, in
  which case the indicator would read `○ rc` for every session. A
  Claude Code session launched from inside a connected session's shell
  inherits the variable and shows `● rc` until it connects and disconnects
  itself.

- **Session timing** (`⏳ 1h02m · 27m api`) - wall-clock time the session has
  existed (`cost.total_duration_ms`) and time spent in model calls
  (`cost.total_api_duration_ms`), so the pair shows how compute-bound the
  session has been. Muted grey - ambient context, not a warning. The `⏳`
  hourglass is deliberately distinct from the beacon's `⏱` turn timer.

- **Weekly-quota exhaustion clock** (`wk 100% ~6:02am`) - the local clock time
  the weekly quota is projected to hit 100% at the _current_ burn rate. Shown
  only past 90% utilization _and_ when that forecast lands before the window
  resets (if you are on pace to make it to reset you will not run out, so it
  stays hidden). The weekday is prefixed only when it is not today
  (`wk 100% ~Tue 6:02am`). Tinted with the same color as line 2's `wk:` quota %,
  so past 90% it reads solid red - running out this early means the quota burned
  too fast.

The remainder of the line is the **progress-beacon** (only when one is active),
field-by-field:

- `⏱` - icon marker; a live beacon exists for the current turn.
- `turn HH:MM (Nm)` - wall-clock time the `begin` beacon was emitted (the
  start of the current turn) and minutes elapsed since. A *turn* is one
  human prompt + the agent's full response to it; only your prompts open
  a new turn. Internal thinking, tool calls, and `AskUserQuestion`
  round-trips all stay within the same turn.
- `step HH:MM (Nm)` - wall-clock time of the most recent `report` beacon
  within this turn, and minutes since. The "I'm still working" anchor -
  if `step` is many minutes old, the agent has gone heads-down without
  checking in. Omitted before the first report fires.
- `~Nm` - the agent's own estimate of wall-clock time remaining until
  the **end of this turn** (not per-step). Read as "the agent thinks
  it's ~5 minutes from done."
- `summary` - the agent's one-line description of current work,
  truncated to 60 chars.
- `~Nm calibrated (X.Yx)` - the agent's `~Nm` multiplied by a bias
  factor derived from the fleet's recent (begin, end) beacon pairs (7-day
  median of `active_elapsed / begin_eta`, gated on n ≥ 20 pairs). Only
  rendered when calibration data is available.

The whole line is colored by **drift**, computed from observed wall-clock
against the original begin estimate:
`(elapsed_so_far + current_eta) / original_begin_eta`. Green = nominal
(< 1.5×), yellow = moderate (1.5–2×), red = material (≥ 2× or elapsed
> 30 min). This catches the lowballed-and-kept-lowballing pattern that
the agent's own self-assessment couldn't flag. Two failure-mode
renderings replace the normal layout when something is off:

- `⏱ no begin · ~Nm · summary` (red) - a `report` fired without a
  preceding `begin` for this turn. The figure may still be useful but
  the wall-clock anchor is missing; the agent should emit a `begin`
  in its next message.
- `⏱ stale Nm` (red) - no beacon has been refreshed in 5+ minutes
  during a live turn. The agent has gone heads-down on its own promise
  to check in.

When the agent emits an `end` beacon, the beacon part of line 3 disappears until
the next turn opens a new beacon lifecycle.

## Color thresholds

Context thresholds gate on raw token counts (the underlying limits - 33K
compact buffer, 250K wrap-nudge caution line - are themselves token
quantities, not fractions, so the gating compares tokens directly):

| field          | green       | yellow      | orange      | red             |
|----------------|-------------|-------------|-------------|-----------------|
| context (200K) | < 100K      | 100–147K    | -           | ≥ 147K          |
| context (1M)   | < 250K      | 250–500K    | 500–947K    | ≥ 947K          |
| cache hit %    | ≥ 90%       | 75–90%      | -           | < 75%           |
| 5h / wk %      | < 75%       | 75–90%      | -           | ≥ 90%           |
| cost           | < $25       | $25–$50     | -           | ≥ $50           |
| cost (w/ subs) | < $35       | $35–$70     | -           | ≥ $70           |
| pace ±X.Yh     | > 5% margin | 0–5% margin | -           | < 0             |

Continuous numeric fields (quota `5h`/`wk` %, `day:` %, cache-hit %, the pace
`±X.Yh` delta, the burn-rate `$/min`, and the API-key budget needle arrow) render
as a smooth green->yellow->red gradient rather than discrete steps. The table
above lists the anchor thresholds; the color fades continuously between them.
Context and per-session cost keep their discrete bands (they carry a distinct
orange mid-band).

Context red is computed as `(window_size − 33K compact buffer) − 20K margin`,
giving ~1–2 turns of headroom before auto-compact fires. Set
`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` (1–100) to override the compact point,
and the red band tracks it.

Context yellow is **token-anchored on 1M models** (250K, the wrap-nudge caution
line - rationale under "Wrap nudge" below) and **fraction-anchored otherwise**
(50%, where model accuracy starts
to degrade - a fill-fraction signal, not a token target). The 1M case keeps the
caution zone visually distinct.

1M models also get an **orange mid-band at 500K** to break up the otherwise
huge yellow span between the caution line and auto-compact - a halfway
cue that the session is genuinely full.

The cost thresholds reflect a personal per-session shape; tweak the
constants in the script if your scale differs.

## Install

```sh
git clone https://github.com/mtschoen/agent-statusline.git ~/agent-statusline
```

Weekly current-rate pace features use the native
[agent-walker](https://github.com/mtschoen/agent-walker) `pace-hourly` command
(`cpp/0.5.0` or newer). Clone agent-walker and run `install.sh` (`install.bat`
on Windows), or set `AGENT_WALKER_BIN` to the binary. If `pace-hourly` fails,
the last good hourly series is retained. With no cached series, the weekly
needle and exhaustion clock are blank, the burn target uses its flat rate,
and `wk:` still shows its cumulative `util / elapsed` projection.

Progress-beacon lookups use `agent-walker beacons-latest` independently. A
failed lookup retains the last successful reply; without one, there is no
beacon to display.

Then configure the statusline for the target CLI. The installer merges the
platform's JSON or TOML configuration while preserving unrelated settings:

```sh
# macOS / Linux / Git Bash (Claude Code by default)
~/agent-statusline/install.sh

# Windows cmd / PowerShell (Claude Code by default)
%USERPROFILE%\agent-statusline\install.bat

# For Antigravity CLI:
~/agent-statusline/install.sh --platform antigravity

# For Pi (retired, unmaintained):
~/agent-statusline/install.sh --platform pi

# For Codex CLI (native footer preset):
~/agent-statusline/install.sh --platform codex

# For Kimi Code CLI:
~/agent-statusline/install.sh --platform kimi
```

It's idempotent - re-run any time and it refreshes only the settings it owns
(including checkout paths on command-backed platforms). Pass `--dry-run` to
preview the merged configuration without writing.

Options:
- `--platform claude`       (default) Installs `settings.json` in `CLAUDE_CONFIG_DIR`. An empty value selects the working directory; an unset variable selects `~/.claude`.
  With `CLAUDE_CONFIG_DIR` set to a non-empty value the status line also keeps its state, logs and preferences in that directory and looks up transcripts there, and nothing is moved or read from `~/.claude` (the installed hooks' stderr redirects and the progress-beacon skill's recency nudge still name `~/.claude`).
- `--platform antigravity`  Installs to `~/.gemini/antigravity-cli/settings.json`
- `--platform qwen`         Installs to `~/.qwen/settings.json`
- `--platform both`         Installs to both Claude and Qwen
- `--platform pi`           (retired, unmaintained) Installs Pi extension loader to `~/.pi/agent/extensions/agent-statusline/index.ts`
- `--platform codex`        Installs a native footer preset to `~/.codex/config.toml`
- `--platform kimi`         Installs `[status_line] command` to `~/.kimi-code/tui.toml`

If you'd rather edit settings by hand, the equivalent block
is:

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash ~/agent-statusline/statusline-command.sh",
    "refreshInterval": 3
  },
  "subagentStatusLine": {
    "type": "command",
    "command": "bash ~/agent-statusline/subagent-statusline.sh"
  }
}
```

Claude Code dispatches `statusLine` to the lead session. The agent panel rows
come from one of two places (see [Per-agent status lines](#per-agent-status-lines)):
on Claude Code 2.1.326 and later the installer registers the `claude-mod` mod
and writes no `subagentStatusLine`, so the block above is the right hand-edit
only on older builds. Omitting `subagentStatusLine` on those builds keeps
Claude Code's default `name · description · token count` rendering in the
agent panel.

To remove the mod by hand:

```sh
claude plugin uninstall agent-statusline-rows@agent-statusline
claude plugin marketplace remove agent-statusline
```

Then rerun the installer on a build below 2.1.326, or restore the
`subagentStatusLine` key above by hand.

`statusLine.refreshInterval` (`install.py` writes `3`) repaints the lead's
footer every N seconds in addition to the normal event-driven updates. Without
it, the footer only redraws on lead-session activity (a new prompt, a tool
call) - so while you're idle waiting on a background Agent Teams teammate
(see [Agent Teams](#per-agent-status-lines) above), the
`teammates:` line and any other time-based segment freeze at whatever they
showed on the last redraw and never move. This is a harness-level setting, not
script content, so unlike editing the `.py`/`.sh` files themselves, **it
requires a session restart (or a fresh `claude` session) to take effect.**

The installer also registers a `SessionStart` hook that runs
`statusline_client.py --ensure-server`, so a resident server for that
configuration directory is already running (or already being spawned) before
the session's first render. See [Architecture](#architecture) for what that
server does and how the client falls back when it isn't reachable.

### Codex CLI

Codex CLI owns its TUI footer rather than invoking a command-style statusline.
Run the installer with `--platform codex` to seed missing or invalid footer
settings in `~/.codex/config.toml`. Existing lists of item IDs retain their order
and formatting, including an empty list that disables the footer. An explicit
`status_line_use_colors = false` is preserved. Unrelated TOML settings and
comments are preserved. If a merge would change unrelated parsed TOML values,
the installer refuses to write. A fresh configuration receives this native preset:

A second ordered array, `tui.terminal_title`, controls the terminal window or
tab title and is seeded and preserved by the same rules (seeded when missing or
not an array of strings, an existing valid array kept as written, including
`[]`). It is a separate vocabulary from `status_line` (Codex's terminal title
items: `activity`, `project-name`, `git-branch`, `model-with-reasoning`,
`thread-name`, and so on), so the footer ids are not reused. The seeded title
is `activity`, `project-name`, `git-branch`, `model-with-reasoning`. The check
for an up-to-date install requires all three settings.

```toml
[tui]
status_line = [
  "run-state",
  "model-with-reasoning",
  "current-dir",
  "project-name",
  "git-branch",
  "branch-changes",
  "pull-request-number",
  "context-used",
  "context-window-size",
  "used-tokens",
  "total-input-tokens",
  "total-output-tokens",
  "five-hour-limit",
  "weekly-limit",
  "permissions",
  "approval-mode",
  "fast-mode",
  "thread-title",
  "task-progress",
]
status_line_use_colors = true
terminal_title = [
  "activity",
  "project-name",
  "git-branch",
  "model-with-reasoning",
]
```

This maps the information Codex exposes natively: activity, model and
reasoning, cwd/project/branch/diff/PR, context usage and window size,
total/input/output tokens, quota, permissions, approval and fast-mode state,
thread title, and plan progress. The verbose
thread UUID is deliberately omitted to leave more room for live telemetry.

Codex currently has no cached-token item, caller-defined shorthand, custom ANSI
spans, external-command item, or multiline extension point. Its color toggle
uses colors derived from the active Codex `/theme`; it cannot apply this
project's Claude cache-read/cache-write/threshold palette. The Claude and Qwen
adapters share the cache-read, hit-rate, and color-ramp formatters (Qwen has no
priced cache-write side, so its cache column omits a write figure Claude's
doesn't) so those semantics are ready for Codex as soon as it exposes either
cached-token data or a command-backed footer item. Until then, the Claude-specific
cache/TTL/cost/burn-rate, transcript walker, teammate summary, and calibrated
progress-beacon rows cannot be carried over. Re-run `/statusline` inside Codex
to interactively adjust the installed field order.

### Kimi Code CLI

Kimi Code CLI runs a command-backed statusline like Claude's and Qwen's
(install with `--platform kimi`), merged into `~/.kimi-code/tui.toml` while
preserving unrelated TOML settings and comments:

```toml
[status_line]
command = "bash ~/agent-statusline/kimi-statusline-command.sh"
```

Requires kimi-code built from source past commit `67dd03149` (the
"status_line config" feature, #2255) — i.e. a release newer than 0.29.2
(`git describe` puts the feature commit 17 commits past the 0.29.2 tag, so
it ships in the NEXT upstream release; a 0.29.2 binary install does NOT
have it).
The installer manages only the `command` key; the sibling `items` key
(kimi's built-in footer slots) is left alone.

On Windows the installed command is the UNQUOTED `py -3 <path>` form:
kimi-code spawns it via Node `spawn(cmd.exe, ["/d", "/s", "/c", command])`
and libuv/cmd `/s` mangle any quoted command string (verified live — the
quoted form exits 2 with a garbage path). The checkout path must therefore
be space-free on Windows; the installer prints a warning when it isn't.

The kimi contract is tighter than the other harnesses in three ways, all
verified against the kimi-code source:

- **Single line only.** The TUI renders just the FIRST stdout line (it
  replaces footer line 1); further lines are ignored. The exit code must be
  0 and the first line non-empty, or the TUI silently falls back to its
  built-in layout. `statusline_lib/kimi.py` therefore composes one line:
  `<spinner> [host] cwd (branch +A -B ↑x ↓y) [session-id] | model | mode |
  PLAN | vX.Y.Z | ui Xms peak Yms`. Context usage is left to kimi's built-in footer
  line 2; the dim timing suffix follows `STATUSLINE_RENDER_TIMING` (default on).
- **300ms kill window.** The command is spawned via `cmd /d/s/c` (Windows)
  or `sh -c` (POSIX), killed (process tree) after 300ms, and throttled to
  one run per second. The window is met by `statusline_client.py`'s fixed
  cost: one interpreter start, one UDP datagram out, one reply in, at most
  150ms of socket wait -- the actual render, including any git or working-tree
  lookup, happens on the resident server, not in this process. The kimi
  payload carries `gitBranch`; the working-tree badge reads the server's
  gitref cache. No transcript walk, no cost rendering.
- **Sparse payload.** The stdin JSON is camelCase: `model`, `cwd`,
  `gitBranch` (nullable), `permissionMode`, `planMode`, `contextUsage`
  (float fraction: 0.047 == 4.7%), `contextTokens`, `maxContextTokens`,
  `sessionId`, `version`. There is NO cost/cache/transcript/rate-limit data, so none of
  the Claude-specific columns (cache, TTL, cost, burn rate, quota, beacon)
  can exist for kimi: even the session-cumulative fields are absent from the
  payload itself.

What renders, left to right: the `[N sessions]` badge (shared SWR-cached
session count, including concurrent Kimi TUI sessions), `(branch)` from the
payload's `gitBranch` with
the `+A -B ↑x ↓y` working-tree badge inside the same parens (matching
kimi-code's built-in footer, which computes diff-vs-HEAD and upstream sync
in-process and never puts them in the payload — ours reads the same numbers
from the SWR gitref cache, so the badge can lag a change by one refresh
cycle and is absent on a cold cache), the
short `[session-id]` badge, the model badge, the Fable quota pool summary when
configured, the permission mode ONLY when it isn't the default `manual`
(`yolo` in red, any other non-default mode in yellow), a `PLAN` badge
when `planMode` is true, a dim `vX.Y.Z` CLI-version badge from the
payload's `version`, and the dim `ui Xms peak Yms` timing suffix.

### Antigravity CLI

Antigravity CLI runs the same `statusline.py` Claude Code does (install with
`--platform antigravity`) - it's a command-backed statusline like Claude's, not
a native footer or TypeScript extension. Its stdin payload shares the
Claude-common shape (`context_window`, `model`, `workspace`, ...) but swaps
`rate_limits`/`cost` for its own `quota` block and adds a few fields Claude's
payload doesn't carry, all handled in `statusline_lib/agy.py`:

- **Quota** - agy's `quota` block holds four windows: `gemini-5h`/`gemini-weekly`
  (the Gemini model quota) and `3p-5h`/`3p-weekly` (third-party-provider quota),
  each `{remaining_fraction, reset_time, reset_in_seconds}`. These map onto the
  same `5h: P% +Hh wk: P% +Hh` render Claude's `rate_limits` produces
  (`used_percentage = (1 - remaining_fraction) * 100`, `resets_at` from
  `reset_time`). Selection is **per horizon, independently**: the `5h:` slot
  shows whichever of `gemini-5h`/`3p-5h` is more utilized, and the `wk:` slot
  shows whichever of `gemini-weekly`/`3p-weekly` is more utilized - the two
  slots can legitimately come from different providers. (An earlier design
  picked one whole provider by its worst-of-two window and rendered both of
  that provider's windows, which could hide the single most-utilized window
  entirely when it was paired with a low-utilization sibling from the same
  provider - comparing window-to-window per horizon means the hottest number
  in each slot can never be hidden.) The `5h:` window uses the same
  **payload-only** extrapolation it uses everywhere (`util / elapsed-so-far`
  projected to the window length). The `wk:` window uses the same weekly pace
  math as Claude's, fed by an hourly spend walk limited to the winning pool
  (`gemini` or `3p`), so it needs `agent-walker`. agy windows do not take part
  in mid-window reset detection.
- **Model badge** - Gemini ids (`"Gemini 3.5 Flash (High)"`) get their own
  family entry: `flash` (bright yellow) and `pro` (bright magenta) are colored
  distinctly, matching the per-family palette the Claude/Qwen badges use. The
  parenthesized reasoning tier (`(High)`) renders as a separate, compact mauve
  tag after the badge rather than being folded into the model name.
- **Agent state** - a small muted `[● working]` / `[○ idle]` tag on line 1
  from agy's `agent_state` field. Absent (and thus a no-op) on every other
  harness, which carries no such field.
- **Terminal width** - agy carries `terminal_width` in the payload instead of
  setting a `$COLUMNS` env var. It's used as the compact-mode width fallback
  only when `$COLUMNS` is unset; `$COLUMNS` always wins when both are present.
- **Cache (per-turn fallback)** - a muted `turn` label followed by a per-**turn**
  `reads / writes / hit%` field from `context_window.current_usage`, with no
  `$` figures. It shows only while the session-cumulative field (below) has
  nothing to show, for example before a readable brain transcript exists, and
  is gated specifically on the
  payload self-identifying as Antigravity (`product == "antigravity"`) - it
  does **not** fire generically whenever the transcript walk finds nothing.
  An earlier version used the latter trigger and was a truthfulness bug: any
  harness whose walk failed for an unrelated reason (missing/renamed
  transcript, a start-of-session race) would silently render this turn-only
  snapshot through the exact same layout and colors as the session-cumulative
  field, indistinguishable from it in form. Two independent safeguards now
  prevent that: the caller-side `product` gate (agy-only), and the `turn`
  label itself, so even in the one payload shape that's allowed to reach this
  fallback, the render can't be misread as the cumulative figure.

**What the brain transcript adds.** agy writes a per-session transcript to
`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl`
(the payload's `transcript_path` can omit the `-cli`; the status line repairs
it). Its `PLANNER_RESPONSE` lines carry a timestamp, a model and token counts,
handled in `statusline_lib/agy_transcript.py`, and feed the same walks Claude
transcripts do:

- **Session-cumulative cache, cost and turn counts** - the `reads ($R) /
  writes ($W) / hit%` column, per-turn and session cost (priced from the
  statusline's own rate table, since agy's payload has no `cost`) and elapsed
  session time.
- **Burn rate, daily budget and weekly pace** - spend walks include the brain
  transcripts.
- **Progress beacons** - the live beacon is read from the transcript.

Limits:

- Session totals cover the session's own transcript only; there is no agy
  subagent transcript discovery.
- TTL eviction detection (`⚠ TTL:N (~$X.XX)`) needs cache-write token counts
  (`cache_creation_tokens`), so it stays silent for transcripts without them.
- The calibrated-ETA multiplier comes from `agent-walker beacons-history`,
  which the statusline does not point at the brain directory.

### Pi extension (retired)

> **Retired / inactive:** The Pi harness is retired. `pi-extension/` is kept in
> tree for reference and is no longer maintained; its price table in
> `pi-extension/renderer.ts` does not track `statusline_lib/cost.py`.

Pi does not run command-style `statusLine` scripts. Instead, it loads a
TypeScript extension that replaces the footer with a multi-line render. The
repo-owned entry point is `pi-extension/index.ts`; install it globally by adding
a loader at `~/.pi/agent/extensions/agent-statusline/index.ts` with an absolute
path to your checkout:

```sh
# Or run installer:
~/agent-statusline/install.sh --platform pi
```

to generate this file automatically from the checkout:

```ts
export { default } from "/home/you/agent-statusline/pi-extension/index.ts";
// Windows example: export { default } from "C:/Users/you/agent-statusline/pi-extension/index.ts";
```

The current Pi port renders the same core signals from Pi's native session
objects: host/cwd/git/session id, model badge, context occupancy, session-wide
input/cache-read/cache-write/output cost split, cache hit %, TTL rewrite count,
API response rate-limit headers when providers expose them, daily-budget and
live burn-rate signals, total cost, diffstat, and session/turn timing. Claude
Code-specific signals that Pi does not currently expose as the same payload
(`rate_limits` weekly quota projections, subagent transcript split, and
progress-beacon calibration) are omitted until Pi surfaces equivalent data or a
separate walker is added.

The Pi footer appends the previous render duration and session peak
(`ui 1.25ms peak 4.80ms`) to line 3. Set `STATUSLINE_RENDER_TIMING=0` before
starting Pi to disable this instrumentation.

The same instrumentation exists on the Python harnesses (Claude Code/Antigravity's
`statusline.py`, Qwen's `qwen_statusline.py`, Kimi's `kimi_statusline.py`): each
reply appends the PREVIOUS render's duration and session peak
(`ui 142.35ms peak 210.11ms`) to its last output line. The resident server
records the figure, since it does the actual rendering: it covers payload-in
to string-out on the server's side only, not the client's round trip, so it
excludes the client's own interpreter startup and its socket wait for the
reply. `STATUSLINE_RENDER_TIMING=0` disables it there too, resolved like
every other `STATUSLINE_*` setting -- the live prefs file outranks the
inherited environment, and one gate drives both the figure and the write
behind it, so re-enabling it live resumes recording rather than showing a
stale duration.

### Per-agent status lines

Each row in the agent panel below the prompt reads `<status icon> <model
badge> <description> | context | cache | cost | elapsed`. Where the rows come
from depends on the Claude Code build:

- **2.1.326 and later: the mod.** The installer registers the `claude-mod`
  mod (`agent-statusline-rows`, from this checkout) and drops
  `subagentStatusLine`. The mod hooks `ui.render` for each agent row and sets
  its body from pure TypeScript formatters, using only the data the engine
  hands it; it reads no transcript. Classic subagents and
  [Agent Teams](https://code.claude.com/docs/en/agent-teams) teammates both get
  rows. The installer prints `agent rows: mod agent-statusline-rows` when it
  registered the mod; `--dry-run` reads the Claude Code version and registers
  nothing.
- **Below 2.1.326, or when registration fails: `subagentStatusLine`.** The
  installer keeps writing the key, the statusline walks that agent's own JSONL
  transcript at
  `~/.claude/projects/<slug>/<sessionId>/subagents/agent-<agentId>.jsonl`,
  and the installer prints `agent rows: subagentStatusLine (<reason>)`. This
  path never fires for teammates.
- **`CLAUDE_CONFIG_DIR` set to another directory.** The installer skips mod
  registration and writes `subagentStatusLine` in that directory's
  `settings.json`, so classic subagents use the legacy row
  renderer. This path never fires for teammates. A literal `~` in the variable
  is a directory name; use the absolute path to the default directory to target
  it explicitly.

On the main statusline, line 3 carries a `teammates: <icon> name badge $cost,
...` summary either way (read from `~/.claude/teams/<name>/config.json` and
each teammate's transcript by `statusline_lib/teams.py`).

Antigravity CLI has no `subagentStatusLine` panel; its payload's `subagents`
list (`{name, role, status}`) renders inline on line 3 as `agents: <glyph> role
(status), ...`.

The status icon is colored (green ✓ complete, red ✗ failed, yellow ●
running, mauve ○ queued); a row whose engine status is `waiting` or `idle`
shows the pause mark. The model badge is magenta for Opus, cyan for Sonnet,
blue for Haiku, green for Fable. Elapsed is dropped once the row reaches a
terminal state. The same color thresholds apply per agent. The quota field is
omitted - it's account-global, identical for every agent, so it would just
clutter the panel.

A mod row carries no beacon ETA and no `LOCAL` prefix, and its context figure
is the engine's token count (the last request's input plus all output so far)
over the engine's context window. Cost comes from the engine's per-agent cost
figure.

### Requirements

- `bash`, `python3` 3.9 or newer (stock macOS `/usr/bin/python3` is 3.9.6 and
  works; `orjson` and `psutil` stay optional), `git` - present on most machines
  that already run Claude Code. Below 3.9 `install.py` refuses, the hooks
  report the requirement as a `systemMessage` (Antigravity CLI hooks only print
  `{}`), and the status line shows it.
  The status-line wrappers check the version of `py -3`, `python3` and `python`
  and show one line when none is 3.9 or newer. A SessionStart hook that cannot
  run is reported as a hook failure on macOS and Linux (re-run `install.sh` to
  update a hook installed by an earlier version); on Windows it still only
  logs. The Codex and Kimi installers additionally need 3.11+ (`tomllib`) and
  say so.
- Claude Code v2.1+ (for the rich JSON payload - earlier versions only sent
  `model` / `session_id` / `cwd`).
- Per-agent rows need Claude Code 2.1.326 or later (the mod) or a build that
  ships `subagentStatusLine` (see
  [docs](https://code.claude.com/docs/en/statusline#subagent-status-lines)).
- Optional: `pip install psutil` enables the `[N sessions]` warning on
  line 1. Without it the warning is suppressed; everything else works
  identically.

### Burn rate & daily budget

The `$/min` burn rate renders in every session. The pace needle's source is
**purely data-driven**: if the payload carries `rate_limits` quota data it's a
subscription (needle = weekly forecast); if not, it's treated as an API-key
session (needle = daily-budget integral, only when a budget is configured).

Set a daily target with `STATUSLINE_DAILY_BUDGET` (funny-money dollars per day,
e.g. `export STATUSLINE_DAILY_BUDGET=100`). It is ignored on subscription
sessions, where the rate limits already define the budget.

The `$/min` number itself is colored by how it compares to a target rate,
**independent of the needle** (the number tracks raw instantaneous speed; the
needle tracks quota/budget pacing). With `r = rate / target`: teal below `0.5x`
(cruising), green `0.5-1.5x` (the on-target band), a green->yellow->red gradient
`1.5-4x`, and red at/above `4x`.

The target is resolved in this order:

1. **Explicit override** - `STATUSLINE_TARGET_RATE` (funny-money dollars per
   minute) always wins when set; `0`/negative/invalid disables the coloring and
   the arrow, and the number stays neutral grey.
2. **Subscription sessions** (rate-limit quota present, env var unset) derive an
   **adaptive weekly-sustainable rate**: the remaining weekly quota (in
   funny-money dollars, calibrated from the window's own utilization/$ ratio)
   spread over the time left until the weekly reset. It rises when you are under
   pace (buffer banked) and falls when over pace. Because this is your *all-week*
   sustainable pace, it sits well below the instantaneous `$1/min` - an active
   burst will usually read "over," which is the point. Falls back to the flat
   default early in the week when utilization is too low (`< 1%`) to calibrate.
3. **Everything else** (API-key / no quota) uses a flat default of `1.0`.

The live rate is followed by a green `→$T` arrow showing the resolved target
rate, so the full burn-rate field reads `$0.85/min →$1.00 ↓` (or e.g.
`$1.20/min →$0.34 ↑` on a subscription). Compact mode and a disabled target both
suppress the arrow.

### Live control (no restart)

The status line subprocess inherits its environment once, when Claude Code
launches, so editing the `env` block in `settings.json` only takes effect on the
next restart. For *live* changes, every `STATUSLINE_*` setting can also be set in
`~/.claude/.statusline-prefs.json`, which the status line reads fresh on every
render. Resolution order is **prefs file > `settings.json` env > built-in
default**.

Antigravity reads its own `~/.gemini/antigravity-cli/.statusline-prefs.json`
instead of the Claude Code prefs file.

Manage the prefs file with `statusline_ctl.py` rather than editing it by hand
(on Windows, use `python` in place of `python3`):

```
python3 statusline_ctl.py list                 # every setting + effective value
python3 statusline_ctl.py set cost off          # hide all $ figures, live
python3 statusline_ctl.py set compact always     # force maximum compaction
python3 statusline_ctl.py set target-rate auto    # derive the →$ target
python3 statusline_ctl.py set beacon off          # hide the progress-beacon ETA
python3 statusline_ctl.py reset target-rate        # fall back to env/default
```

Friendly keys map to the env vars: `cost` (`STATUSLINE_HIDE_COST`, inverted),
`compact` (`STATUSLINE_COMPACT`), `target-rate` (`STATUSLINE_TARGET_RATE`;
`<$/min>`, `auto`, or `off`), `daily-budget` (`STATUSLINE_DAILY_BUDGET`),
`verbose-pace` (`STATUSLINE_VERBOSE_PACE`), `beacon` (`STATUSLINE_BEACON`,
gates the beacon-ETA render), `utilization-log` (`STATUSLINE_UTILIZATION_LOG`,
the quota sample log in the Quota section), `fable-quota` (`STATUSLINE_FABLE_QUOTA`), and
`fable-quota-host` (`STATUSLINE_FABLE_QUOTA_HOST`, `<host[:port]>` or `off`). In Claude Code, the `/statusline` skill wraps this
CLI so natural-language requests ("hide the cost", "pin the target to $0.50") map
to the right command.

### Compact mode

`STATUSLINE_COMPACT` controls how aggressively line 2 sheds embellishments:

| value | behavior |
|-------|----------|
| `auto` (default) | measures the rendered width against `$COLUMNS` (set by Claude Code >= 2.1.153; falls back to the full line on older versions where it is unset) and progressively drops embellishments until line 2 fits |
| `0` | forces the full line (all embellishments on) |
| `1` | forces maximum compaction (all embellishments off) |

In `auto` mode, embellishments are dropped in this order until the line fits:
the full-breakdown **output** figure, then the **input** figure (the two
widest-only cost components), then the session diffstat (`+A/-B`), then the
cache `$` parens, then the target-rate arrow, then cache hit%, then the quota
pace numbers, then the TTL wasted-$ estimate, then the `last $X.XX` turn cost.
The narrowest windows then enter a super-minimal tier that drops the
whole live `$/min` field, then the context percentage, and finally the context
window-size denominator. The cache read/write token counts, TTL count, session
cost, context used-token count, and model badge are never dropped - so the cache
field's essential core (read / write / hit%) is the last of it to go.

The widest layout therefore shows all four cost components -
`input (cost) / read (cost) / write (cost) / output (cost) / hit%` - which sum
to the session's token cost (the `input` and `output` figures are the two the
cache pair alone omits: fresh uncached input and generated output). They are the
first to shed, so narrower terminals fall back to the familiar
`read / write / hit%`.

### Hiding cost (`STATUSLINE_HIDE_COST`)

Set `STATUSLINE_HIDE_COST` to `1` (or `true`/`on`/`yes`) to suppress **every
dollar-denominated figure** on line 2: the session cost, the `last $X.XX` turn
cost, the `$/min` burn rate
and its target arrow, the API-key `day:` budget, the cache `$` parens, and the
TTL wasted-$ estimate. Everything non-dollar stays - the cache read/write token
counts and hit%, the TTL eviction **count**, the context field, and the quota
`5h:`/`wk:` percentages with their `+Hh` time-to-limit projections:

```
opus4.8] | 165.3K / 1.00M (16.5%) | 6.79M / 250.6K / 96% hit | 5h: 22% +9.9h wk: 30% +143.5h
```

The quota line is the point: it keeps the useful "how much runway is left"
signal as a percentage and a projected number of hours, without ever attaching a
dollar amount to a session you might have to discard and restart. Unset (the
default) shows money as before. It composes with `STATUSLINE_COMPACT` - the
money switch is an override, so hidden figures never reappear just because the
terminal is wide.

## Why this and not [other-statusline]?

Several great Claude Code statuslines already exist; this is just mine, made
public in case it's useful. What it emphasizes:

- **Pace projection in absolute hours**, not burn-rate %, so the headroom
  signal reads as time rather than ratio.
- **Session-wide cache hit %** by walking the transcript and any subagent
  JSONLs (Claude Code's stdin payload only carries per-turn cache data).
- **Stdlib-only Python** with no `jq` / node dependency - a thin bash shim
  forwards to `statusline.py` + the `statusline_lib` package; no install step
  beyond `git clone` (optional `psutil` / `orjson` only add a feature / speed).
- **Layered layout** - location row stays uncluttered on line 1, metrics
  on line 2, live turn ETA on line 3 only when a beacon is active.

If you want progress bars, themes, or powerline glyphs,
[ccstatusline](https://github.com/sirmalloc/ccstatusline) is great. If you
want pace tracking with burn-rate % deltas,
[claude-pace](https://github.com/Astro-Han/claude-pace) is great.

## Wrap nudge

The Opus 1M-context tier bills at a **flat per-token rate** - there is no
surcharge above 200K (confirmed against current Anthropic docs and against
`~/.claude.json` billing across 28 Opus[1m] sessions). Cost still scales
**linearly** with carried context, though: every turn re-reads the whole prefix
at the 0.1x cache-read rate, and an idle gap past the cache TTL re-writes it
all at the 2x write rate - a fresh session's one-time prefix write pays for
itself within a few turns (arithmetic in `statusline_lib/nudge.py`). Add that
model recall degrades as the window fills, and long sessions are worth wrapping
even without a pricing cliff. This repo ships an optional hook (`wrap_nudge.py`) that injects a gentle signal
to the agent to chain through the wrap skill with a handoff at the next natural
stopping point when a session crosses **250K** tokens, plus one follow-up
escalation if it keeps running past **300K**. The message carries the live
occupancy so the agent can act on it concretely.

It does **not** interrupt in-progress work. Once the current ask or plan task
reaches a natural stopping point, the agent runs the wrap skill in chain mode,
continuing in a fresh background session. Work that genuinely needs to keep
going long keeps going: there is no hard ceiling. The agent skips the signal if
a wrap or chain already happened or the owner declined that session.

**How it works.** On every statusline render, `statusline_lib/server_render.py`
writes live occupancy and a render timestamp (`ctx_used`, `window_size`, `ts`)
to a per-session file under `state_dir()` (`~/.claude/state/` or
`~/.gemini/antigravity-cli/state/`) via `write_ctx_state`. When `wrap_nudge.py`
runs on a Claude-compatible `UserPromptSubmit` hook, it reads that state file.
On Antigravity CLI `PreInvocation`, it also reads the newest `PLANNER_RESPONSE`
near the tail of `transcriptPath` (bounded backward tail read, not a
full-transcript scan) so headless runs and rapid multi-step turns still see
live prompt occupancy, and compares the render `ts` against the planner
record's `created_at` so whichever usable sample is newer wins (including after
compaction drops occupancy). A per-session stage marker file
(`wrap-nudge-<session>`) records `"250k"` then `"300k"`, so each stage fires at
most once per session, and concurrent sessions never cross signals.

**Antigravity CLI registration (generated by the installer).**
`install.sh --platform antigravity` / `install.bat --platform antigravity`
configure `statusLine` in `~/.gemini/antigravity-cli/settings.json` and merge
the `"agent-statusline"` `SessionStart`
(`statusline_client.py --ensure-server --statusline-platform antigravity`) and
`PreInvocation` (`wrap_nudge.py --statusline-platform antigravity`) entries
into `~/.gemini/config/hooks.json`, preserving every other hook group and any
existing `"enabled"` opt-out on `"agent-statusline"`. Because Antigravity CLI
executes hook commands via `sh -c` on Unix and `cmd /c` on Windows and parses
hook stdout as JSON, the generated entries invoke Python directly (`python3` on
POSIX, `py -3` on Windows) with no shell stderr redirection or `|| true` /
`; exit 0` suffix. Error handling happens inside Python: `wrap_nudge.py` logs
unhandled exceptions to `wrap_nudge_hook.log` under `app_dir()`, emits `{}` on
stdout (including below the Python 3.9 floor), and exits 0.

**Claude Code and manual `UserPromptSubmit` registration.** `--platform claude`
does not register `wrap_nudge.py` and removes any existing `wrap_nudge.py`
entry from Claude Code's `settings.json` (the `wrap` mod owns the Claude Code
nudge). If you wire `wrap_nudge.py` manually into a Claude-compatible
`UserPromptSubmit` hook, wrap stderr redirection and force exit 0 in the shell
command so a broken interpreter launch can never exit 2 (which would block
prompt submission):

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "python3 ~/agent-statusline/wrap_nudge.py 2>>\"$HOME/.claude/wrap_nudge_hook.log\" || true" } ] }
    ]
  }
}
```

On Windows, Claude-compatible `UserPromptSubmit` hooks run via PowerShell (not
cmd), so a manual command uses PowerShell syntax: `py -3 "...\wrap_nudge.py"
2>>"$HOME\.claude\wrap_nudge_hook.log"; exit 0`.

Set `CLAUDE_STATE_DIR` to relocate the state and marker files (the test suite
uses this to avoid touching real state). The threshold and message text live in
`statusline_lib/nudge.py`.

## Architecture

Two processes cooperate per configuration directory (`~/.claude`, `~/.qwen`,
or the platform equivalent). A thin client does the actual per-render work:
the root-level `statusline.py`, `subagent_statusline.py`,
`qwen_statusline.py`, and `kimi_statusline.py` entry points all forward into
`statusline_client.py`'s `main(kind, argv)`, which reads the harness payload
from stdin, sends one UDP datagram to `127.0.0.1:<port>` (the port read from
`state_dir()/server.json`), waits at most 150ms for one reply, and prints it
verbatim. The datagram carries the render kind, the payload, and the
client's code-version digest as JSON; the reply is the rendered line, or a
signal that the client's code disagrees with the server's.

All computation happens in one resident server per configuration directory
(`statusline_lib/server.py`, entry point `statusline_server.py`). It binds a
random localhost UDP port, serves each render inline on its receive loop
from in-memory per-session, per-cwd, and machine-wide state, and runs
anything that can block (git, psutil, HTTP, the walker) on a four-thread
worker pool that the receive loop never waits on.

If the client gets no reply inside its timeout, finds no live server, or
detects a code-version mismatch, it prints a fallback line - the last render
it has on record if one is still fresh, otherwise a line built from the
payload alone - and single-flight spawns a replacement server without
waiting on it (a stale spawn-lock file keeps a herd of clients from racing
to spawn duplicates). On a version mismatch the client asks the outdated
server to shut down before spawning the new one, so pulling a checkout
update takes effect on the session's next render rather than never.

The `SessionStart` hook that `install.sh` / `install.bat` register runs
`statusline_client.py --ensure-server` once per session start, so the first
real render of a session rarely pays the cost of spawning a server itself.
Manage a running server directly (on Windows, use `python` in place of
`python3`):

```
python3 statusline_ctl.py server status    # pid, port, version, uptime
python3 statusline_ctl.py server stop      # ask it to shut down
python3 statusline_ctl.py server restart   # stop it, then start a fresh one
```

## Logs

The resident server truncate-writes the latest stdin payload it served to
`.statusline-input.log` (the `claude` render kind) and
`.subagent-statusline-input.log` (the `subagent` render kind), both under the
harness's configuration directory (`~/.claude` by default), and appends any
Python errors to `.statusline-error.log`. Useful for diagnosing layout issues
or seeing what fields a future Claude Code version starts sending.

## License

MIT - see [LICENSE](LICENSE).

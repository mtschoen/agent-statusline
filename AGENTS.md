# agent-statusline

## Local pre-commit gate (ruff format + check)

CI's "Lint (Linux)" job runs two hard ruff gates: `ruff format --check .` and
`ruff check .`. The Claude PostToolUse hook (`.claude/settings.json`) runs
`ruff check` + aislop and now auto-applies `ruff format` on each edited `.py`,
but only during Claude sessions - manual edits and other machines bypass it.
The committed git hook at `hooks/pre-commit` is the authoritative gate: it
re-runs both CI ruff commands and blocks the commit on any finding, so an
unformatted file can never reach CI again (it slipped through twice before:
PR #7 burnrate.py, then verify_cache_cost_split.py - both format-only).

`core.hooksPath` is per-clone local config and is NOT auto-installed. Wire it up
once per machine after cloning:

    git config core.hooksPath hooks

Verify with `git config core.hooksPath` (should print `hooks`). The hook resolves
`ruff` from PATH, falling back to `python -m ruff` / `python3 -m ruff`.

## CI OS switches

Per-OS test satellites and nightly legs in `.gitea/workflows/ci.yml` and
`.gitea/workflows/nightly.yml` respect repository Actions variables:

- `WINDOWS_CI`: disables `Test (Windows)` and `Nightly (Windows)` when set to
  `off` (case-insensitive). Delete it or set `on` to re-enable.
- `LINUX_CI`: disables `Test (Linux)`, `Unit tests (Linux, Python 3.9 floor)`
  and `Nightly (Linux)` when set to `off`.
- `MACOS_CI`: opt-in for `Nightly (macOS)` (runs only when set to `on`;
  dormant by default).
- `NIGHTLY_CI`: disables scheduled runs of `.gitea/workflows/nightly.yml` when
  set to `off` (manual `workflow_dispatch` still runs).

Neither `WINDOWS_CI` nor `LINUX_CI` ever skips `Classify changed paths`
(`changes`) or `Test (core)`: both run on `platform-agnostic-light` so an
offline OS pool cannot block PR verification.

## Pin-only pull requests skip the heavy jobs

The `changes` job in `.gitea/workflows/ci.yml` runs `ci/classify-changed-paths.py`
on `platform-agnostic-light` on pull requests. When the only path changed since
the merge base is `.aislop/fork-commit` (an aislop pin bump), `Lint (Linux)`,
`Test (core)`, `Test (Linux)`, `Unit tests (Linux, Python 3.9 floor)` and
`Test (Windows)` are skipped by a job-level `if:`; the separate aislop workflow
still runs. Verify on the next real pin-only PR that Skipped satisfies the `*`
context. Other non-cancelled runs, including pushes and classifier failures,
run `Lint (Linux)`, `Test (core)`, and the enabled OS jobs. Tests:
`scripts/verify_ci_classifier.py`.

## Python floor: 3.9, with an old-syntax guard

The supported floor is `python_floor.MIN_PYTHON` (3.9, stock macOS
`/usr/bin/python3`). Below it, `wrap_nudge.py`, `statusline_client.py` and
`install.py` print one stderr line and exit (0 for hooks, 1 for the installer);
the hooks and the client also say it on stdout, because the installed hook
commands send stderr to a log.
Those entry files and `python_floor.py` must therefore stay parseable by very
old Python 3: no f-strings, annotations or walrus (`verify_wrap_nudge_python_floor.py`
enforces it). The real installer lives in `installer.py`; `install.py` is the
thin guard. In `statusline_lib`, use `from __future__ import annotations` for
`X | None` annotations and `timezone.utc`, not `datetime.UTC`; scripts use
`scripts/_compat.py` for `pairwise`, `zip(strict=True)` and `stdlib_module_names`.
CI runs the verify suite on 3.9 as well as the coverage-gated newer interpreter.

## Quality gate: aislop

This project uses **aislop** as a deterministic quality gate for AI-written code
(narrative comments, swallowed exceptions, `as any`, dead stubs, oversized
functions, etc.) across TS/JS, Python, Go, Rust, Ruby, PHP, Java, and C#.

CI runs the verified prebuilt fork archive via
`schoen/schoen-lab/.gitea/actions/run-aislop@main` against `.aislop/fork-commit`
and `.aislop/fork-archive-digests`; registry publishing is retired. Set up the
same commit-built scanner locally outside the
repo (so aislop does not scan its own source), then link it into `node_modules/`
so `npm run lint:aislop` and `.claude/settings.json` (`node_modules/.bin/aislop`)
use the exact same CLI as CI:

```sh
commit=$(tr -d '[:space:]' < .aislop/fork-commit)
git clone https://gitea.fleet.sticktoitive.net/schoen/aislop.git "$scanner_dir"
git -C "$scanner_dir" checkout "$commit"
test "$(git -C "$scanner_dir" rev-parse HEAD)" = "$commit"
pm=$(node -p 'require(process.argv[1]).packageManager' "$scanner_dir/package.json")
(cd "$scanner_dir" && npx -y "$pm" install --prefer-offline --frozen-lockfile)
npm install --no-save --package-lock=false --ignore-scripts --install-links=false "$scanner_dir"
```

Keep `$scanner_dir` at an absolute path outside this checkout and leave it in
place while linked; it requires the Node version in `$scanner_dir/package.json`
`engines.node`. Do NOT use `npx aislop` (pulls upstream) or a global floating
install. `npm ci` alone does not install the scanner: after `npm ci`, removing
`$scanner_dir`, or updating `.aislop/fork-commit`, re-checkout/rebuild
`$scanner_dir` and re-run the `npm install --no-save ...` link command. Before
reporting local gate results, verify `git -C "$scanner_dir" rev-parse HEAD`
matches `.aislop/fork-commit`.

- **Before declaring work complete**, run `node_modules/.bin/aislop scan .` and address findings.
- **Before committing**, run `node_modules/.bin/aislop scan --staged` (staged files only).
- `node_modules/.bin/aislop fix` auto-clears mechanical issues (formatting, unused imports, dead
  code); `node_modules/.bin/aislop fix --claude` hands the rest back with full context.
- `npm run lint:aislop` (runs `node node_modules/aislop/dist/cli.js ci .`) is
  the gate - exits non-zero if local setup is missing or the score drops below
  the threshold in `.aislop/config.yml`. Treat a failing gate like a failing test.
- **Restructure first; suppress only a proven false positive.** When a finding
  is real, fix the code. When the rule is provably wrong about this repo (read
  the rule in `node_modules/aislop/dist/` or `$scanner_dir/src/` before
  deciding), use the narrowest mechanism that exists: an inline
  `# aislop-ignore-next-line <rule> -- <one-line reason>` directive on the one
  offending line, never a repo-wide `rules:` entry and never a lowered
  `failBelow`. Every such site must state why. Directive sites today: two Python
  `import statusline_client` lines (see `.aislop/config.yml` and issue #23)
  and three imports of the engine-provided `'claude-code'` module in
  `claude-mod/hooks/` (a mod API the Claude Code engine supplies at load time,
  not an npm package). `aislop scan .` prints "Suppressed N finding(s)" for the
  directives that actually silence a finding; the Python sites currently
  silence nothing, so it prints 3. A rise in that count means a new
  suppression.
- The pinned fork gate scores 95 against a floor of 90, with fourteen
  `complexity/file-too-large` findings. Check `npm run lint:aislop` before
  pushing anything that adds a file or grows one past 400 lines.
- **Dependency audits:** `npm audit` in this repo only covers the minimal
  devtools manifest; audit the scanner's actual dependency tree inside
  `"$scanner_dir"` with its pinned pnpm (`npx -y "$pm" audit`). See `SMOKE.md`
  for Bash/PowerShell parity checks.

## kimi-code: the source checkout runs ahead of releases

Before declaring a kimi-code capability missing (from public docs, the
changelog, or strings in the installed binary), check the user's source
checkout at `~/kimi-code` - it routinely carries merged-but-unreleased
features. 2026-07-28: `status_line` support (commit 67dd03149, PR #2255)
was in the checkout but in no release <= 0.29.2, and the public changelog
showed nothing. The installed binary at `~/.kimi-code/bin/kimi.exe` trails
the checkout by one or more releases.

## Coverage gate: 100% on statusline_lib


The verify suite (`scripts/verify_*.py`) is held at **100% line coverage of
`statusline_lib/`** (reached 2026-06-10). On pull requests and pushes, CI runs
the full suite under coverage once in `Test (core)` on `platform-agnostic-light`
via `ci/run-verify.py --coverage` and fails below 100% - treat an uncovered
line like a failing test. Per-OS satellites (`Test (Linux)` and
`Test (Windows)`) run `ci/run-verify.py --only-os-specific` without coverage,
and `.gitea/workflows/nightly.yml` runs the full coverage-gated suite across
Linux, Windows, and (once `MACOS_CI=on`) macOS. Platform branches must be
covered on every OS: patch `os.name` in the test to force the foreign arm.
Entry-point glue (statusline.py, subagent_statusline.py, qwen_statusline.py,
kimi_statusline.py, install.py, wrap_nudge.py, statusline_client.py,
statusline_client_support.py, statusline_server.py) is outside the measured
scope - keep logic in `statusline_lib`, glue thin.

Measure locally (bash; on Windows, use `python` in place of `python3`):

    python3 ci/run-verify.py --coverage

Current numbers: `TEST-REPORT.md`. No pragmas or exclusions: dead code gets
deleted, "unreachable" lines get restructured until the guard is live - the
same restructure-first policy as the aislop gate.

Tests must build their own fixtures (temp dirs, `os.utime`-pinned mtimes
against a synthetic window start) and never lean on live `~/.claude` data:
coverage that comes from the dev machine's real transcripts evaporates on a
clean CI runner (13 lines failed the gate's first run exactly this way).

## Render-budget invariant (no long sync calls in the render path)

Five production incidents share one disease: a mechanism meant to keep
renders fast instead let something run unbounded. 2026-07-02 (SMB per-file
stats plus walker timeout stalls, 20s renders), 2026-07-10 (psutil attribute
expansion, 11s renders), 2026-07-11 (beacons-history over an SMB root, 5s
timeout stalls), and 2026-07-16 (pace and spend transcript walks over an SMB
extra root, roughly 5.5s renders) were all a synchronous call blocking inside
a render; because Claude Code kills and replaces the render subprocess at its
refresh interval (roughly 3s), no render ever finished, the TTL cache could
never be rewritten, and the statusline froze at the session's first
pre-token render, `0 / 1.00M`. 2026-09-02 was a different disease from the
same family: not a slow render but unbounded process creation. Six sessions
plus CI drove renders to between 7 and 19 seconds against a 3 second refresh
interval; the harness killed only each overdue render's shell wrapper, so the
Python process survived as an orphan, and the mechanism built to keep renders
fast (a detached child process spawned per stale cache entry) multiplied
until the machine held roughly 1,000 Python processes and no idle CPU.

The render path is now a thin client, not a full interpreter doing the work.
`statusline_client.py` reads the harness payload from stdin, sends one UDP
datagram to the port named in `state_dir()/server.json`, waits at most 150ms
for one reply, and prints it verbatim. On a timeout, a dead port, a missing
server file, or a code-version mismatch it prints a fallback (the last
recorded render, or a payload-only line if none exists) and single-flight
spawns a replacement server without waiting on it. Holding the spawn lock is
not on its own a licence to spawn: the client re-reads `server.json` once it
holds the lock and abandons the spawn when the file has changed since the
snapshot it decided on and now names a server built from this checkout, which
is how a client delayed past another client's replacement starts nothing. All
computation lives in one resident server per `app_dir()`:
`statusline_lib/server.py` binds a
random localhost UDP port, serves each render inline on its receive loop
from in-memory per-session, per-cwd, and machine-wide state tables, and runs
everything that can block (git, psutil, HTTP, the walker) on a worker pool
bounded at four threads that the receive loop never waits on. Pool jobs carry
no deadline of their own; they are bounded by their own subprocess and HTTP
timeouts, still enforced by `scripts/verify_render_budget_static.py` across
`statusline_lib`, plus the four-thread ceiling.

`scripts/verify_render_budget_static.py` enforces the AST-level half of the
invariant mechanically: the client files (`statusline_client.py` and the
`statusline_client_support.py` it reaches through a lazy import) import
nothing outside the standard library except their one declared,
function-local exception; the client makes exactly one socket send and one
receive on its hot path; and every subprocess call reachable from
`statusline_lib` carries an explicit `timeout=` no greater than 2s, with
`Popen` and `time.sleep` banned there. The one exception is the background
pace-hourly refresh (`pace._walk_pace_hourly`, called only from
`refresh_pace_hourly_cache` on the worker pool, which no render waits on): it
may take up to 30s, a fixed-spelling exemption in
`scripts/_render_budget_exemptions.py`. CI runs
`scripts/verify_render_budget_static.py` and
`scripts/verify_render_budget_static_regressions.py` on every run; the live
end-to-end wall-clock benchmark lives in `scripts/benchmark_render_budget.py`
and is run manually on a quiet box (`python3 scripts/benchmark_render_budget.py`;
Windows: `python`). It imports and runs those static checks as well as
measuring a live server round trip (a real server on a random port, a real client subprocess, the
median of nine runs, the better of three attempts), which must beat a 200ms
budget, overridable via `STATUSLINE_TEST_CLIENT_BUDGET_MS` and measured at
roughly 40ms on the development machine. `scripts/verify_server_concurrency.py`
holds the ceiling at one server and four workers under fifty concurrent
renders. If a new data source can't fit inside a worker-pool job's own
timeouts, it doesn't belong in the server either - cache it, delegate it to
the walker, or precompute it from a hook.

The stale-while-revalidate rule is unchanged in shape, only in mechanism: a
cache reader still serves whatever it has, stale included, and still hands
recomputation elsewhere rather than blocking on it. "Elsewhere" is now
`server_jobs.request_refresh` and the worker pool, not a detached child
process. Git ref (`statusline_lib/gitref.py`), the beacons-latest walker
lookup (`statusline_lib/beacon_cache.py`), the session-count psutil scan, the
pace hourly series (one `agent-walker pace-hourly` call; a failed call keeps
the last good series), the burn-rate spend rescan, and the calibrated-ETA
bias-factor lookup all serve their cache stale-or-absent and submit
recomputation as a pool job keyed by `(kind, str(argument))`, which keeps
refreshes scoped per cwd and per window rather than starving every working
directory but one. A new walk-priced or otherwise non-trivial data source
should go through the same job, not grow its own inline TTL cache or its own
thread.

Claude Code renders the status line while a session is idle, so every
per-cwd refresh job fires on its TTL around the clock, not just while the
user types. A short TTL is only safe for cheap work. Gate an expensive job on
a cheap change fingerprint instead, as `gitref.py`'s `git-worktree` refresh
does: it probes HEAD plus the index file's `(mtime_ns, size)` and reruns
`git diff --numstat` only when they move or a max age passes. Before that
split, an idle session in a Unity-sized monorepo spent ~13 cores for a second
every ~6s on a diff the Claude line never showed.

Platform routing is pinned once, at spawn: a spawned server's own argv
carries no `--statusline-platform` flag, so `ensure_server` pins the render's
resolved platform into `STATUSLINE_PLATFORM` in the spawned server's
environment. That is what keeps a Kimi or Qwen client from starting a server
that writes its state where that harness never reads it, and one pin per
server covers every render and every refresh that server goes on to serve.

Performance tiers: a client render is a fixed cost, roughly 65ms of
interpreter and import plus at most 150ms of socket wait before it falls
back. A server render is single-digit milliseconds from payload to string,
since it pays no interpreter startup: the receive thread reads memory, warm
caches, small state files, and the session's own appended transcript bytes
(`server_state.read_appended`). Every other transcript read is a pool job
served stale-while-revalidate -- the beacon anchor scan, a teammate's cost
walk and a subagent row's walk all come out of
`statusline_lib/transcript_summaries.py`, which answers from a process-wide
table keyed by `(kind, path)` and validated against the file's
`(size, mtime_ns)`, and hands recomputation to the pool.
Spawn-per-render harnesses that still shell out to the client (Claude Code,
Qwen, Antigravity) pay the client's fixed cost on top of whatever their own
process launch costs; Kimi's 300ms kill window and Claude Code's roughly 3s
refresh interval both have comfortable headroom above it.

## Debugging the compact-mode width gate

`statusline_lib/compact.py` auto-sheds line-2 fields only when the rendered width
exceeds `$COLUMNS`. When auto-shrink looks broken, check the width source before
the logic:

- A `Bash`/shell subprocess does NOT inherit `COLUMNS`, so an `echo $COLUMNS`
  from a tool call reads empty - that is NOT the value the statusline sees.
- Claude Code (>= 2.1.153, confirmed on 2.1.160) still sets `COLUMNS` to the
  terminal width before invoking the client, but the client itself does not
  render: it forwards its own `COLUMNS` as a field on the request it sends
  the resident server, which applies it for that one render. So the process
  that reads `COLUMNS` is the client and the process that renders is the
  server. The raw stdin payload is logged per-render to
  `~/.claude/.statusline-input.log` (`server_render.write_input_log`), which
  is the record of what the client forwarded.
- So "shrinking never happens" usually just means the terminal is wider than
  line 2 (e.g. 316 cols) - drag the window narrow, or force it with
  `STATUSLINE_COMPACT=always`, to see fields drop in `DROP_ORDER`.

## Live prefs override env (debugging "my setting isn't taking effect")

Every `STATUSLINE_*` setting resolves as: `~/.claude/.statusline-prefs.json`
(written by `statusline_ctl.py`) > `settings.json` `env` block > built-in
default. The prefs file is read fresh on every render; the env block is only
inherited at Claude Code launch. Two consequences when debugging:

- An env edit in `settings.json` does nothing until restart AND can still be
  silently shadowed by a forgotten prefs override. Check
  `python3 statusline_ctl.py list` (Windows: `python`) first - it shows every
  key's effective source.
- To change behavior live (no restart), go through `statusline_ctl.py set` /
  `reset`, not the env block.

## Agent rows: the mod, and the subagentStatusLine gap for teammates

On Claude Code 2.1.326 and later the installer registers `claude-mod/` (the
`agent-statusline-rows` mod, `statusline_lib/claude_mod_install.py`) and drops
`subagentStatusLine`; the mod draws rows for subagents AND teammates from the
engine's own data. The gap below applies only to the `subagentStatusLine`
path, still used on older builds, when registration fails, and for any
alternate Claude config directory (`CLAUDE_CONFIG_DIR` other than `~/.claude`),
which skips mod registration and takes the legacy renderer even on new builds.

**Two renderers, one format.** The Python formatters and
`claude-mod/hooks/format.ts` must agree. After any formatting change in the
Python formatters, make the matching change in `claude-mod/hooks/format.ts`;
the mod's tests hold the TypeScript to cases generated from Python. Generate
them into a temporary mod copy with
`python3 scripts/verify_claude_mod_parity.py --write <path>/claude-mod/hooks/parity-cases.ts`
(Windows: `python`), then run `claude plugin test <path>/claude-mod`; this is a
local-only check (CI has no `claude` binary), see `SMOKE.md`.

`subagentStatusLine` is documented for classic Task-tool subagents only
(`/en/sub-agents`). Agent Teams teammates (`run_in_background: true` + a
`name`, spawned under `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`) are a separate
Claude Code feature with no equivalent per-row rendering hook - confirmed
empirically 2026-07-02 by dispatching a real named background agent and
diffing `.subagent-statusline-input.log`: the payload updated for a blocking
foreground subagent but never once for the teammate, even while its own
transcript JSONL kept growing. Don't spend time trying to make
`subagent_statusline.py` pick up teammate rows - Claude Code just doesn't
invoke it for them.

The workaround lives on the **main** statusline instead:
`statusline_lib/teams.py` polls `~/.claude/teams/<name>/config.json` (which
Claude Code writes live) plus each teammate's own transcript JSONL, and
`format_teammates()` renders a `teammates: ...` summary on line 3. Two
non-obvious bits if you touch that module:
- Teammate transcript filenames don't match the config's `agentId`
  (`watchme@session-xxx`) - they're `agent-a<name>-<hash>.jsonl` on disk, so
  lookup is a case-insensitive substring scan on the bare name, same as the
  fallback scan `subagent_statusline.py` already uses for task ids.
- There's no explicit running/idle field in `config.json`; "active" is
  inferred from the transcript's mtime against a 30s threshold, matching
  Claude Code's own idle-row-hide window per the agent-teams docs.

# Bundled Session Monitor Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan inline, task by task. Delegate only when separately authorized. Steps use checkboxes for tracking.

**Goal:** Make agent-statusline independently monitor local sessions and power progress beacons and session nudges even when no custom statusline is rendered, starting with Codex and Claude Code.

**Architecture:** Bundle the monitor inside `statusline_lib/monitor/` and run it in the existing resident server. Harness adapters feed local observations into a shared session model; renderers and hooks consume its snapshots. Other suite tools use a versioned local JSON interface, and configured remote quota providers supply optional enrichment.

**Tech Stack:** Python 3.11+, standard library, existing bounded worker pool and localhost transport, atomic JSON snapshots, incremental local JSONL readers, native harness hooks. Keep existing optional accelerators and provider integrations.

## Global constraints

- A standalone repository installation must work without schoen-lab, inference-manager, agent-walker, jq, Bash on Windows, or third-party Python packages. Reuse `statusline_lib/process_safe.py` for subprocesses.
- The one permitted external dependency boundary is optional centralized network enrichment. Never fall back to direct Anthropic requests from individual statuslines.
- Keep all locally derivable capabilities available without the renderer or optional accelerators. A genuinely missing source produces an explicit unknown or estimated value, not zero or fabricated precision.
- Keep progress-beacon's agent instructions in its bundled skill. Move observation, parsing, calibration and deterministic reminders into the monitor. Session nudge is a monitor policy; `/wrap` remains a separate user-invoked skill and is never executed automatically.
- Preserve deployed entry points, existing harness support, footer preferences, permission settings, and single-flight startup. No Codex fork is required for this milestone.
- Work only in a dedicated locked worktree. Do not change the running satellite checkout while developing. Branch starts at `gitea/main` commit `86fe683`.
- Keep the current four-worker ceiling, 150ms client socket timeout, render-budget checks, and 100% `statusline_lib` line coverage on Windows and Linux. Use injected clocks for behavioral tests; poll conditions with deadlines for process tests.
- Never use session-lifetime token totals as context occupancy. Preserve cache-read and reasoning subset semantics per harness. Do not add both a subset and its parent to a total.
- Scope discovery to registered session paths and configured harness roots. No full-home scans or guessing the current session from the newest file.
- No machine-specific paths, em dashes, lowered quality gates, production dependencies on test helpers, or real user transcript fixtures.

## Evidence and boundaries

The existing `server_render.render_claude_request` writes nudge context state, while `beacon_cache` and `beacon` schedule walker-backed work when rendering. `server.serve_forever` exits based on render inactivity. These couplings explain why suppressing rendering suppresses useful side effects.

The installed Codex 0.153.4 session inspected on 2026-09-08 had a local rollout even though its history mode was `paginated`. It contained task lifecycle events, assistant messages with beacon text, and paired `token_usage_record` / `token_count` observations. This is evidence for that version, not a promise that all future versions retain that storage format. Isolate the adapter and report unsupported/missing sources through diagnostics.

[Codex hooks](https://learn.chatgpt.com/docs/hooks) provide session and tool lifecycle inputs and supported context-injection events. Their transcript representation is not a stable public schema. Verify installed hook behavior in a temporary home before registering production hooks. [Repeated token-count observations](https://github.com/openai/codex/issues/14489) can carry unchanged usage during rate-limit updates; counting each record as new work overcounts.

The [app-server protocol](https://learn.chatgpt.com/docs/app-server) is an alternative future adapter for clients that own a connection. Do not resume a thread or assume a second process can subscribe to an existing CLI's in-process connection just to observe it. Stock [Codex footer items](https://github.com/openai/codex/blob/main/codex-rs/tui/src/bottom_pane/status_line_setup.rs) remain built-in selections. A custom-rendering fork is a separate project that can consume this monitor's JSON.

Follow-up evidence from 2026-09-08: the local GPT-6-Astra catalog specifies a 272,000 default context window, an 872,000 maximum, and 95% effective context, explaining the displayed 258,400 budget. These are separate capabilities; the larger maximum is not active in this session. Current upstream [model metadata logic](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/openai_models.rs) defaults auto-compaction to 90% of the resolved raw window, or 244,800 here, bounded by any smaller configured limit. Verify this against the installed version when implementing. A compaction record in this thread carries a 247,670-token usage record, consistent with crossing that threshold; the preceding ordinary usage report was 239,842. Polling only ordinary usage reports can therefore miss the crossing.

The [footer implementation](https://github.com/openai/codex/blob/main/codex-rs/tui/src/chatwidget/status_surfaces.rs) displays cumulative uncached input plus output as `used-tokens`. It is not occupancy. Its [percentage calculation](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs) subtracts a 12,000-token baseline from both occupied tokens and effective capacity. A recorded 70,068 current tokens thus produced 24% used, while cumulative uncached input plus output was 367,284. Do not invert the rounded footer percentage to derive precise occupancy. The user's preference is to hand off before the first compaction, rather than treating a post-compaction drop as a fresh session.

The user subsequently authorized longer Codex sessions. On 2026-09-08, the personal Codex configuration was backed up and set to `model_context_window = 872000`. A fresh GPT-6-Astra request succeeded and its rollout reported `model_context_window: 828400`. With the current model-default calculation, the expected compaction trigger is 784,800. The existing process still needs a restart/resume to load this setting. Treat these numbers as a verified personal configuration example, not portable installer defaults. Codex's planned nudge must scale with the selected window rather than inheriting Claude's absolute 250K policy.

## Ownership and public contract

| Files | Responsibility |
| --- | --- |
| `statusline_lib/monitor/model.py`, `reducer.py` | Versioned normalized events, snapshots and deterministic state transitions |
| `statusline_lib/monitor/store.py`, `sources.py` | Atomic snapshots, durable hook inbox, bounded cursors and recovery |
| `statusline_lib/monitor/codex.py`, `claude.py` | Harness-specific transcript and payload normalization |
| `statusline_lib/monitor/service.py` | Registration, scheduling, worker results, session liveness |
| `statusline_lib/monitor/beacons.py`, `policies.py` | Beacon lifecycle/calibration and deterministic reminder decisions |
| `statusline_lib/monitor/cli.py`, `hooks.py`, `install.py` | Local interface, hook translation, managed installation |
| `statusline_monitor.py` | Thin command entry point |
| Existing `server*`, `beacon*`, `nudge*` modules | Integration and compatibility wrappers, without duplicate policy implementations |
| `docs/session-monitor.md` | Durable contract, installation, diagnostics and limitations |

`model.py` defines typed dictionaries for `SessionKey`, `Observation`, and `Snapshot`, with `JsonValue` as the recursive JSON value alias. `SessionKey` contains `harness` and `session_id`; its state-file key uses a digest of both values, avoiding sanitized-name collisions. A monitor lives in the harness's resolved state directory, respecting `CODEX_HOME` and existing platform overrides.

`Observation` contains `event_id`, `key`, `turn_id` (nullable), `kind`, `observed_at` (UTC epoch seconds), `source`, and `data`. Kinds are `session_started`, `turn_started`, `usage`, `assistant_text`, `turn_completed`, `turn_aborted`, `compacted`, and `session_ended`. Source position plus generation supplies stable IDs where the harness lacks IDs. Assistant text is ephemeral input; persist only derived beacon data, never copied conversation bodies.

`Snapshot` includes `schema_version: 1`, `key`, `revision`, `turn_id`, `lifecycle`, `observed_at`, `ingested_at`, `source_health`, `context`, `compaction`, `usage`, `beacon`, `reminders`, and `quota`. Nullable values stay null. Source health records `current`, `catching_up`, `stale`, `unavailable`, or `unsupported`, independently of whether the session is active.

- `context`: `used_tokens`, `window_tokens`, `remaining_tokens`, `quality` (`reported`, `estimated`, `unknown`), and observation provenance. A new turn or compaction invalidates old occupancy until refreshed. Inactivity alone does not change known occupancy when the reader is caught up.
- `compaction`: `count`, `last_compacted_at`, `trigger_tokens`, `trigger_scope` (`total`, `body_after_prefix`, `unknown`), `scope_used_tokens`, `remaining_until_trigger`, and threshold provenance/quality. Keep raw model capacity, effective context capacity and compaction trigger distinct. Resolve effective configuration plus model metadata instead of hard-coding 244,800 or inferring the trigger from the displayed percentage. If prefix-scoped growth cannot be measured, leave headroom unknown and use the conservative window-based nudge.
- `usage`: `session_total` and `turn_total`, each with input, cached-input, cache-write, output, and reasoning token fields, plus `complete` and `generation`. Unknown components remain null; exact field definitions and subset behavior are adapter-specific and documented.
- `beacon`: latest kind, begin timestamp/estimate, update timestamp/estimate, summary, drift, missing/stale state, and calibration sample count. Turn aborts do not become successful calibration samples.
- `reminders`: separate delivery records and explicit offered/declined acknowledgments. Writing hook output means delivery attempted, not proof that the agent offered a wrap or that the user declined it.
- `quota`: optional source, observation time, freshness and provider data. Preserve local rate-limit observations even when centralized enrichment is unavailable.

Public commands (all Python entry points are usable without shell wrappers):

```text
python statusline_monitor.py register --harness codex --session-id SESSION --transcript-path PATH
python statusline_monitor.py snapshot --harness codex --session-id SESSION --json
python statusline_monitor.py hook --harness codex
python statusline_monitor.py acknowledge --harness codex --session-id SESSION --reminder wrap --outcome declined
python statusline_monitor.py doctor --harness codex --json
```

`register` persists a registration before single-flight startup. `snapshot` reads an atomic file without starting or resuming a model session; it returns a schema-valid unavailable result when absent. `hook` reads native JSON on stdin and prints only native hook JSON on stdout. `acknowledge` accepts `offered` or `declined`, records an explicit local action through the durable inbox, and never interprets arbitrary transcript text as consent. `doctor` reports paths, adapter capability, last ingestion, daemon state and provider health without credentials or transcript text. Unknown schema versions are an explicit diagnostic.

## Task 1: Establish adapter evidence and executable fixtures

**Files:** Create `scripts/verify_monitor_codex.py`, `scripts/verify_monitor_claude.py`, and `scripts/_monitor_fixtures.py`; update the evidence section of this plan with observed schema differences.

**Interfaces:** Fixtures return native JSON dictionaries consumed by `normalize_codex(record: dict, key: SessionKey, source: str, position: int) -> list[Observation]` and `normalize_claude(record: dict, key: SessionKey, source: str, position: int) -> list[Observation]`, implemented in Task 3. Fixture helpers are test-only.

- [ ] Inspect installed Codex hook support and schema using official documentation and an isolated temporary `CODEX_HOME`. Capture the actual hook configuration format, supported event names, timeout behavior, session/turn IDs and transcript path availability. For Claude, inspect local transcript shapes and installed hook configuration with content redacted. Record results in the plan before writing production adapter code.
- [ ] Construct synthetic fixtures for those shapes: task start/complete/abort, commentary/final messages, usage records, duplicate rate-limit-only events, compaction, absent fields, and malformed values. Include a paginated-mode session with a rollout and an explicit no-rollout case. Do not read Codex's private SQLite databases in production in this milestone.
- [ ] Write failing checks that select assistant output, reject user/tool text as beacons, and preserve explicit session/turn identity. Example fixture assertion:

```python
events = normalize_codex(user_message_record, key, "rollout", 0)
assert not any(event["kind"] == "assistant_text" for event in events)
```

- [ ] Run `python scripts/verify_monitor_codex.py` and `python scripts/verify_monitor_claude.py`; confirm failure is due to missing adapters. Keep this test-first work with Tasks 2 and 3 before the first feature commit.

## Task 2: Define reduction, persistence and replay semantics

**Files:** Create `statusline_lib/monitor/__init__.py`, `model.py`, `reducer.py`, `store.py`, `sources.py`; create `scripts/verify_monitor_state.py`, `scripts/verify_monitor_sources.py`.

**Interfaces:** `empty_snapshot(key: SessionKey) -> Snapshot`; `reduce_observation(snapshot: Snapshot, observation: Observation) -> Snapshot`; `read_snapshot(directory: Path, key: SessionKey) -> Snapshot`; `write_snapshot(directory: Path, snapshot: Snapshot) -> None`; `read_batch(path: Path, offset: int, maximum_bytes: int) -> tuple[list[tuple[int, dict]], int, bool]`. The bool indicates more unread bytes, not source health.

- [ ] Write fixtures that persist/reload a snapshot, replay the same observations, reset a truncated/replaced file generation, and interleave two sessions. Test partial final lines, invalid JSON, oversized lines, inaccessible files, atomic replacement failure, and unsupported snapshot schema. Check explicit diagnostics rather than swallowed failures.

```python
once = reduce_observation(empty_snapshot(key), usage_observation)
twice = reduce_observation(once, usage_observation)
assert twice == once
assert read_batch(partial_line_path, 0, 262144)[1] == 0
```

- [ ] Run both new verification scripts and establish the expected red failures.
- [ ] Implement input validation and atomic write/replace with unique temporary filenames. Persist cursor, source generation and accumulator together in one checkpoint so a crash cannot advance one without the other. Keep a bounded recent ID set plus cursor/high-water accounting; never retain an unbounded event-ID list.
- [ ] Cap each transcript batch at 256 KiB; preserve incomplete trailing bytes for the next batch. Scan oversized lines in bounded chunks, record that a record was skipped, and mark affected data incomplete. Detect shrink, replacement and prefix changes, then rebuild derived state in worker batches; do not add rebuilt totals to prior totals. Keep reminder delivery state separate from rebuildable transcript state.
- [ ] Run `python scripts/verify_monitor_state.py` and `python scripts/verify_monitor_sources.py`. Commit the passing foundation with an imperative `feat:` subject and a body explaining render-independent recovery.

## Task 3: Normalize Codex and Claude usage correctly

**Files:** Create `statusline_lib/monitor/codex.py`, `claude.py`; complete `scripts/verify_monitor_codex.py` and `scripts/verify_monitor_claude.py` from Task 1.

**Interfaces:** Implement the two `normalize_*` functions defined in Task 1. Add `normalize_claude_payload(payload: dict, observed_at: float) -> list[Observation]` for authoritative statusline payload observations; availability of that extra source must not govern local monitoring.

- [ ] Add reducer checks for duplicated usage, multiple model calls within one turn, repeated cumulative totals, totals reset, resumes, model/window changes, compaction and interrupted turns. Test cached input as a subset of Codex input, reasoning as a subset of output, and Claude's separate cache counters. Include the 70,068 current / 367,284 blended cumulative example, a lower auto-compaction override, prefix-scoped triggers, and compaction metadata whose latest usage is newer than the preceding ordinary token event. Preserve the compaction count across context resets and restarts.

```python
snapshot = reduce_observation(empty_snapshot(key), first_totals)
snapshot = reduce_observation(snapshot, rate_limit_only_repeat)
assert snapshot["usage"]["session_total"]["input_tokens"] == 1000
assert snapshot["usage"]["session_total"]["cached_input_tokens"] == 800
assert snapshot["context"]["used_tokens"] != 1800
```

- [ ] Run both adapter scripts and confirm these new cases fail before implementation.
- [ ] Choose one usage authority for each observed Codex schema, using `token_count.info` cumulative totals when present; the paired `token_usage_record` is not counted again. Derive per-turn cost usage from cumulative differences at known turn boundaries. For a partial history without a boundary, report incomplete turn totals rather than guessing. Treat rate-limit-only changes as quota changes.
- [ ] Derive context from the current request's reported usage/window semantics verified in Task 1, keeping an estimate label where reconstruction is required. Do not substitute session cumulative tokens. Prefer Claude's current payload occupancy when available; without a payload use verified transcript request usage as an estimate and expose missing window metadata. Do not claim exact remaining tokens when the window is unknown.
- [ ] Normalize turn lifecycle and assistant beacon text from each native shape. Deduplicate message representations using native item/message identity; never concatenate unrelated messages to manufacture a beacon. Run the adapter and state scripts, then commit.

## Task 4: Schedule monitoring independently of rendering

**Files:** Create `statusline_lib/monitor/service.py`; modify `statusline_lib/server.py`, `server_entry.py`, `server_state.py`, `server_socket.py`; create `scripts/verify_monitor_service.py`; extend `scripts/verify_server_loop.py`, `verify_server_concurrency.py`.

**Interfaces:** `MonitorService(directory: Path, clock: Callable[[], float], submit: Callable)`, with `register(key: SessionKey, transcript_path: Path) -> None`, `tick(now: float) -> None`, and `has_live_sessions(now: float) -> bool`. `submit` wraps the existing pool's keyed refresh mechanism. Workers return observations/checkpoints; the receive loop is the single owner applying results and publishing snapshots.

- [ ] Write a fake-clock test that registers a transcript, appends usage and beacons, advances scheduling, and observes a new snapshot with zero render requests. Repeat with continuous render requests to prove monitoring cannot starve. Verify pool saturation does not block socket handling.

```python
service.register(key, transcript_path)
append_record(transcript_path, next_usage_record)
clock.advance(2)
service.tick(clock())
drain_test_jobs()
service.tick(clock())
assert read_snapshot(directory, key)["revision"] > previous_revision
```

- [ ] Run the new service test and confirm failure before wiring the scheduler.
- [ ] Schedule active registered sessions every 2 seconds and idle registered sessions every 30 seconds, with one pending job per source. Run housekeeping on both receive timeout and successful receive paths. Keep all bulk reads and provider work on the existing pool; use fair admission so a large replay cannot starve another session.
- [ ] Persist registrations and restore them after a crash. A closed turn becomes idle, not an ended session. Explicit SessionEnd retires a session after final ingestion. For abandoned sessions, suspend polling after 30 minutes without source or hook activity and label lifecycle unknown; the next hook reactivates it. Do not invent successful completion or calibration on lease expiry.
- [ ] Only allow idle server exit when there are no live registrations, queued durable events or pending ingestion. Retain derived snapshots for 7 days after last activity, and persistent reminder decisions until explicit session retirement plus the same retention window. Use existing housekeeping mechanisms; no background process per session.
- [ ] Run the new service test, `python scripts/verify_server_loop.py`, `python scripts/verify_server_concurrency.py`, and `python scripts/verify_render_budget_static.py`. Commit the independent monitoring loop.

## Task 5: Make local beacon monitoring and calibration complete

**Files:** Create `statusline_lib/monitor/beacons.py`; modify `statusline_lib/beacon.py`, `beacon_anchors.py`, `beacon_cache.py`; create `scripts/verify_monitor_beacons.py`; extend the existing `scripts/verify_beacon_*.py` checks.

**Interfaces:** `reduce_beacon(snapshot: Snapshot, text: str, observed_at: float) -> Snapshot`; `beacon_reminder(snapshot: Snapshot, now: float) -> str | None`. `reducer.py` delegates assistant text handling to `reduce_beacon`. Reuse existing beacon parsing and calibration formulas by moving them, leaving forwarding wrappers while callers migrate.

- [ ] Add failing synthetic lifecycle checks for begin/update/end, invalid JSON, repeated messages, missing begin, stale updates, turn abort, compaction, restart and two concurrent sessions. Run the new script to establish red.

```python
snapshot = reduce_beacon(snapshot, begin_text, 1000)
snapshot = reduce_beacon(snapshot, update_text, 1060)
assert snapshot["beacon"]["begin_at"] == 1000
assert snapshot["beacon"]["updated_at"] == 1060
assert beacon_reminder(snapshot, 1061) is None
```

- [ ] Persist beacon anchors and successful completed-turn calibration samples from local events. Port current objective drift and historical bias calculations without changing formulas. Read registered historical sources in bounded worker jobs for cold-start calibration. Export sample count and unavailable history explicitly.
- [ ] Remove the compulsory walker path from beacon cache refresh. A missing, failing, or version-incompatible walker must use the local implementation; a compatible walker is optional acceleration with the same normalized results. Keep formatting in `beacon.py` as a snapshot consumer.
- [ ] Preserve existing reminder thresholds from the bundled skill/hooks while moving their executable rules to this module; pin those values in tests. A stale reminder is evaluated on a supported hook event; the monitor does not inject model messages itself. Run new and existing beacon scripts and commit.

## Task 6: Deliver monitor policies through portable hooks and CLI

**Files:** Create `statusline_lib/monitor/policies.py`, `hooks.py`, `cli.py`, `statusline_monitor.py`; modify `wrap_nudge.py`, `statusline_lib/nudge.py`; create `scripts/verify_monitor_hooks.py`, `verify_monitor_cli.py`; extend `scripts/verify_wrap_nudge.py`.

**Interfaces:** `evaluate_reminders(snapshot: Snapshot, event_name: str, now: float) -> list[dict]`; `handle_hook(harness: str, payload: dict, directory: Path, now: float) -> dict`; `main(arguments: list[str] | None = None) -> int`. Reminder dictionaries contain `id`, `kind` and `text`; their identity includes session, turn where applicable, and policy version.

- [ ] Write failing tests that pass native Codex and Claude hook payloads to `handle_hook`, preserve session identity, and emit the correct native `additionalContext` shape only on supported hook events. Unknown/malformed hook input yields neutral valid output plus a local diagnostic; stdout must not contain logs. Check two parallel hooks do not both claim the same reminder.

```python
first = handle_hook("codex", prompt_hook, directory, 1000)
second = handle_hook("codex", prompt_hook, directory, 1000)
assert "additionalContext" in first["hookSpecificOutput"]
assert "additionalContext" not in second.get("hookSpecificOutput", {})
```

- [ ] Run the hook and CLI scripts, confirming missing behavior fails.
- [ ] Implement the documented commands and a durable per-session inbox using unique atomic files. Hooks register the source, enqueue their observation, and ensure server startup without waiting for a replay. Reserve reminder delivery atomically through an exclusive per-reminder claim file; handle expiry/retry using injected time and record delivery attempts separately from offered/declined acknowledgments. A process crash after writing stdout can cause a later retry; do not promise exactly-once delivery without a harness acknowledgment protocol.
- [ ] At prompt and supported post-tool boundaries, read a caught-up snapshot for the same session and turn. Suppress context nudges for catching-up, unknown, or invalidated occupancy. For Codex, fire at 80% of the effective window or when measured usage in the compaction trigger's own scope reaches 80% of that trigger; either condition suffices. Do not apply an absolute 250K cap to Codex. If only one threshold is known, use that one; if neither is known, report unavailable headroom instead of inventing a limit. Retain Claude's existing occupancy trigger of `min(250_000, floor(0.80 * window_tokens))` where window size is known, otherwise 250,000 when occupancy itself is usable, plus the compaction-aware trigger when available. Label estimates and unknown headroom honestly. The 80% rule is a product policy, not a provider billing boundary.
- [ ] Pin both Codex configurations in policy tests: the 272,000 raw window warns at 195,840, leaving 48,960 before its nominal compaction trigger; the 872,000 raw window warns at 627,840, leaving 156,960 before its nominal trigger. At 250,000 current tokens the larger Codex configuration must not emit a context nudge, while the existing Claude policy still does where its metadata permits. Recompute thresholds after model or configuration changes, never from session cumulative usage.
- [ ] Add a regression test that crosses the warning threshold during multiple tool calls within one user turn and gets a reminder on the next supported hook, without waiting for another prompt. Also test that a large single response can cross the compaction threshold between observations: the policy is advance warning, not a guarantee against compaction. After an observed compaction, retain its count and offer a handoff at the next natural stopping point if no wrap reminder has already been delivered; low post-compaction occupancy must not hide that the preferred boundary was missed.
- [ ] Keep natural-stopping-point wording and the user-only `/wrap` action. Once delivery succeeds, avoid repeating it each tool call; explicit offered/declined state suppresses further wrap reminders. Migrate old `wrap-nudge-*` markers as prior delivery records, never as user decisions. Keep `wrap_nudge.py` as a forwarding entry point during migration.
- [ ] Run monitor hooks/CLI/nudge scripts, including permission-denied/full-disk diagnostics and stderr separation, then commit.

## Task 7: Install standalone monitoring and migrate render consumers

**Files:** Create `statusline_lib/monitor/install.py`; modify `install.py`, `statusline_lib/codex_install.py`, `server_install.py`, `nudge_install.py`, `server_render.py`, `base.py`, `skills/progress-beacon/SKILL.md`, and its two existing hook scripts; create `scripts/verify_monitor_install.py`; extend `scripts/verify_codex_install.py`, `verify_server_side_effects.py` and existing installer merge tests.

**Interfaces:** `merge_monitor_hooks(harness: str, configuration: dict, repository: Path) -> dict` for JSON hook registries; Codex's installed-version configuration goes through the verified format from Task 1. `normalize_claude_payload` feeds the observation path before rendering; render formatting consumes snapshots and does not advance policy state.

- [ ] Write failing installation tests in isolated homes: install twice, custom footer order, unrelated hooks, paths with spaces, Windows command quoting, `CODEX_HOME`, uninstall, and absent optional dependencies. Test monitor installation with custom rendering disabled.

```python
merged = merge_monitor_hooks("claude", settings, repository)
assert merge_monitor_hooks("claude", merged, repository) == merged
assert merged["permissions"] == settings["permissions"]
```

- [ ] Run monitor and Codex installer tests to establish red before changes.
- [ ] Install native lifecycle/observation hooks for Codex and Claude using only documented capabilities verified in Task 1. Replace only this project's managed hook entries. Do not reset Codex `status_line`, `approval_policy`, permission profiles, model, or trust settings while installing monitoring. Unsupported hook versions must be diagnosed explicitly; support manual registration and polling without claiming hook reminders work there.
- [ ] Keep the progress-beacon skill as the instruction interface and use the bundled Python hook command for reminders. Convert old Bash scripts to compatibility shims for Unix installations. No skill hook should require agent-walker or jq. Apply skill-creator/writing-skills guidance when changing skill text.
- [ ] Separate payload observation from formatting in `server_render.py`. Preserve authoritative payload enrichment and last-render fallbacks while moving context writes, beacon refresh and policy state out of renderer functions. Audit other supported harness installers and preserve their working behavior; share the portable runtime wherever their local source/hook contracts are supported, and document unsupported capabilities explicitly.
- [ ] Test `fable_quota.py` with the monitor running and rendering disabled. Keep the existing configured provider endpoint, bounded worker refresh, cached failure handling and locally observed quota submission. Test configured, absent, offline and stale provider states; no direct provider API fallback. The monitor snapshot exposes enrichment without requiring an inference-manager import.
- [ ] Run installer merge tests, `python scripts/verify_server_side_effects.py`, the beacon/nudge scripts and render-budget checks. Commit the complete installation path.

## Task 8: Verify standalone behavior and document the contract

**Files:** Create `scripts/verify_monitor_standalone.py`, `docs/session-monitor.md`; update `README.md`, `AGENTS.md`, `skills/progress-beacon/README.md`, and relevant inline module docs. Update CI syntax discovery to include the new package and thin entry point. Do not hand-edit `TEST-REPORT.md`.

- [ ] Add an end-to-end temporary-home test using a real resident server and actual hook/CLI subprocesses. Use the repository's process helpers and condition polling. Run with standard-library-only Python (`-S`), no walker on PATH, no schoen-lab on PYTHONPATH, no provider configured, and no renderer requests. Append synthetic Codex and Claude observations, then read snapshots and invoke reminder hooks.

```python
assert snapshot["usage"]["turn_total"]["input_tokens"] == 1200
assert snapshot["beacon"]["summary"] == "Verify the parser"
assert snapshot["quota"] is None
assert hook_output["hookSpecificOutput"]["additionalContext"]
```

- [ ] Extend that test for server termination/restart, concurrent sessions, partial writes, duplicate token records, compaction, missing window, and offline quota. Assert state and command outcomes, not elapsed wall-clock deltas. Verify all child processes terminate during cleanup.
- [ ] Run the full verify suite under coverage as documented in `AGENTS.md`, plus `ruff check .`, `ruff format --check .`, `aislop scan .`, and `aislop ci .`. Confirm 100% line coverage for `statusline_lib`, including the new subpackage, on Linux and Windows CI. Before pushing, also run `npm audit`; before committing, run the staged aislop scan. Keep the existing performance benchmark as the explicitly permitted benchmark exception to fake-clock tests.
- [ ] Smoke-test an isolated real Codex session on Windows with the native footer retained, hooked monitor startup, a beacon-bearing assistant turn, and updated context snapshot. Repeat Claude's real hook path with rendering disabled. Use controlled fixtures for the high-context threshold; do not burn tokens to fill a real session. Report any host/harness verification gap honestly.
- [ ] Apply docs-update: document installation/removal, standalone defaults, source quality/freshness, context versus cumulative usage, hook limitations, policy ownership, explicit acknowledgment semantics, optional quota, and JSON schema compatibility. Update claims that renders are the sole producers of monitoring state. Preserve the public `statusline.py` entry point.
- [ ] Review the complete change against the acceptance map below and current repository requirements. Fold durable decisions into `docs/session-monitor.md`; delete this temporary plan at branch completion and remove its `PLAN.md` inbox link. Integrate through the repository's normal reviewed branch workflow.

## Acceptance map

| User requirement | Demonstrating tasks |
| --- | --- |
| Monitor ships with statusline, no schoen-lab dependency | 2, 4, 7, 8 |
| Hidden/unavailable renderer does not stop monitoring | 4, 7, 8 |
| Codex per-turn usage and remaining context when available | 1, 3, 8 |
| Beacons work locally, skill owns agent instructions | 5, 6, 7 |
| Session nudge is deterministic and never auto-runs wrap | 6, 8 |
| Optional centralized quota enriches without becoming required | 7, 8 |
| Other suite tools can consume the same monitor | 2, 6, 8 |
| Concurrent sessions, restarts and duplicate events are safe | 2, 3, 4, 6, 8 |
| Existing statusline installation and render budgets survive | 4, 7, 8 |

Implementation has not started. The plan was checked against the agreed design and the current upstream worktree; the existing receive-loop and wrap-nudge verification scripts passed before planning changes.

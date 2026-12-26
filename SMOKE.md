# Smoke test

For the Codex footer installer, run from the repository root.

## Floor

```powershell
python scripts/verify_codex_install.py
```

## Bar

Run the real installer with an isolated home. A custom footer (status line, colors and terminal title) must remain
byte-identical and the installer must report `already current`.

```powershell
$smokeHome = Join-Path ([System.IO.Path]::GetTempPath()) ('codex-footer-' + [guid]::NewGuid())
$previousProfile = $env:USERPROFILE
$previousHome = $env:HOME
try {
    # Windows Python resolves ~ from USERPROFILE; POSIX Python resolves it
    # from HOME. Override both so the installer never reaches the real home.
    $env:USERPROFILE = $smokeHome
    $env:HOME = $smokeHome
    New-Item -ItemType Directory -Path "$smokeHome/.codex" | Out-Null
    $configuration = "$smokeHome/.codex/config.toml"
    $customFooter = "[tui]`nstatus_line = ['context-remaining']`nstatus_line_use_colors = false`nterminal_title = ['activity']`n"
    [System.IO.File]::WriteAllText($configuration, $customFooter)
    $installOutput = python install.py --repo . --platform codex | Out-String
    if ($LASTEXITCODE -ne 0) { throw 'Installer failed' }
    if ($installOutput -notmatch 'already current') { throw 'Not already current' }
    if ([System.IO.File]::ReadAllText($configuration) -cne $customFooter) {
        throw 'Custom footer changed'
    }
} finally {
    $env:USERPROFILE = $previousProfile
    $env:HOME = $previousHome
}
```

The temporary home may be kept for inspection. No running Codex restart is
needed to verify installer preservation.

## Agent row mod

The mod in `claude-mod/` draws Claude Code's agent rows. Validation is local
and touches no Claude Code configuration. The test uses a temporary copy so
its generated Python/TypeScript parity input never enters the checkout; run
both from the repository root (on Windows, use `python` in place of `python3`):

```sh
scratch=$(mktemp -d)
cp -R claude-mod "$scratch/claude-mod"
python3 scripts/verify_claude_mod_parity.py --write "$scratch/claude-mod/hooks/parity-cases.ts"
claude plugin validate "$scratch/claude-mod"
claude plugin test "$scratch/claude-mod"
```

On-screen check, owner attended, after the installer has run on the machine:
open a new Claude Code session, then start one subagent and one named
teammate at the top of a turn. Both must have a row with icon, badge,
description, context, cache, cost and elapsed in the usual colors, and Claude
Code must show no startup warning about `subagentStatusLine`.

## Render-budget benchmark

The live wall-clock render-budget benchmark is intentionally outside PR and
push CI (`scripts/verify_*.py`) so loaded shared runners do not fail correct
code; CI runs `scripts/verify_render_budget_static.py` and
`scripts/verify_render_budget_static_regressions.py` on every run. Run the
live benchmark by hand on a quiet box from the repository root (on Windows, use
`python` in place of `python3`):

```sh
python3 scripts/benchmark_render_budget.py
```

It runs the static render-budget guards, then measures a live client round trip
against a real resident server (best of three medians of nine runs against the
200 ms budget, overridable via `STATUSLINE_TEST_CLIENT_BUDGET_MS`) and repeats
the measurement with an unreachable quota host.

## Local aislop gate

After building and linking `$scanner_dir` at `.aislop/fork-commit` (see
`AGENTS.md`), verify the local gate matches the direct CI binary, scans >= 20
files, and meets the `.aislop/config.yml` floor of 90.

Bash:

```sh
test "$(git -C "$scanner_dir" rev-parse HEAD)" = "$(tr -d '[:space:]' < .aislop/fork-commit)"
npm run lint:aislop -- --json
node "$scanner_dir/dist/cli.js" ci . --json
./node_modules/.bin/aislop scan . --json
```

PowerShell:

```powershell
if ((git -C $scannerDir rev-parse HEAD).Trim() -ne (Get-Content .aislop/fork-commit -Raw).Trim()) { throw 'Pin mismatch' }
npm run lint:aislop -- --json
node "$scannerDir/dist/cli.js" ci . --json
& .\node_modules\.bin\aislop.cmd scan . --json
```

Check missing-setup handling and re-linking: remove `node_modules` (or run
`npm ci --ignore-scripts`), confirm `npm run lint:aislop` exits non-zero even
when a global `aislop` is on `PATH`, then re-run `npm install --no-save --package-lock=false --ignore-scripts --install-links=false "$scanner_dir"` and confirm `npm run lint:aislop` passes again. Audit both `npm audit` here and `npx -y "$pm" audit` inside `"$scanner_dir"`.

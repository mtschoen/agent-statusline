# Smoke test

For the Codex footer installer, run from the repository root.

## Floor

```powershell
python scripts/verify_codex_install.py
```

## Bar

Run the real installer with an isolated home. A custom footer must remain
byte-identical and the installer must report `already current`.

```powershell
$smokeHome = Join-Path $env:TEMP ('codex-footer-' + [guid]::NewGuid())
$previousProfile = $env:USERPROFILE
try {
    $env:USERPROFILE = $smokeHome
    New-Item -ItemType Directory -Path "$smokeHome/.codex" | Out-Null
    $configuration = "$smokeHome/.codex/config.toml"
    $customFooter = "[tui]`nstatus_line = ['context-remaining']`nstatus_line_use_colors = false`n"
    [System.IO.File]::WriteAllText($configuration, $customFooter)
    python install.py --repo . --platform codex
    if ($LASTEXITCODE -ne 0) { throw 'Installer failed' }
    if ([System.IO.File]::ReadAllText($configuration) -cne $customFooter) {
        throw 'Custom footer changed'
    }
} finally {
    $env:USERPROFILE = $previousProfile
}
```

The temporary home may be kept for inspection. No running Codex restart is
needed to verify installer preservation.

## Agent row mod

The mod in `claude-mod/` draws Claude Code's agent rows. Validation is local
and touches no Claude Code configuration. The test uses a temporary copy so
its generated Python/TypeScript parity input never enters the checkout; run
both from the repository root.

```sh
scratch=$(mktemp -d)
cp -R claude-mod "$scratch/claude-mod"
python scripts/verify_claude_mod_parity.py --write "$scratch/claude-mod/hooks/parity-cases.ts"
claude plugin validate "$scratch/claude-mod"
claude plugin test "$scratch/claude-mod"
```

On-screen check, owner attended, after the installer has run on the machine:
open a new Claude Code session, then start one subagent and one named
teammate at the top of a turn. Both must have a row with icon, badge,
description, context, cache, cost and elapsed in the usual colors, and Claude
Code must show no startup warning about `subagentStatusLine`.

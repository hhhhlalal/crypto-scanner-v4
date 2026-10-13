---
when_to_use: "Inspect the research dashboard and PWA using an available real browser."
allowed-tools: Read, Glob, Grep, Bash, Edit, Write
version: 1.0.0
name: playwright
description: "Use when the task requires automating a real browser from the terminal (navigation, form filling, snapshots, screenshots, data extraction, UI-flow debugging) via `playwright-cli` or the bundled wrapper script."
---

> Crypto-scanner integration: read the [project usage and compatibility guide](../../../docs/AGENT_SKILLS.md). Source commits, file hashes and local adaptations are recorded in the [upstream lock](../upstream.lock.json). Load only the skill needed for the current development or research task.

# Playwright CLI Skill

Drive a real browser from the terminal using `playwright-cli`. Prefer the bundled wrapper script so the CLI works even when it is not globally installed.
Treat this skill as CLI-first automation. Do not pivot to `@playwright/test` unless the user explicitly asks for test files.

## Prerequisite check (required)

Before proposing commands, check whether `npx` is available (the wrapper depends on it):

```bash
command -v npx >/dev/null 2>&1
```

If it is not available, pause and ask the user to install Node.js/npm (which provides `npx`). Provide these steps verbatim:

```bash
# Verify Node/npm are installed
node --version
npm --version

# If missing, install Node.js/npm, then:
npm install -g @playwright/cli@latest
playwright-cli --help
```

Once `npx` is present, proceed with the wrapper script. A global install of `playwright-cli` is optional.

## Skill path (set once)

```bash
export CRYPTO_SCANNER_PWCLI="$PWD/.agents/skills/playwright/scripts/playwright_cli.sh"
```

Run these commands from the crypto-scanner repository root. On Windows, use Git Bash or WSL for this Bash wrapper. Node.js/npm and a usable browser remain prerequisites.

## Quick start

Use the wrapper script:

```bash
"$CRYPTO_SCANNER_PWCLI" open https://playwright.dev --headed
"$CRYPTO_SCANNER_PWCLI" snapshot
"$CRYPTO_SCANNER_PWCLI" click e15
"$CRYPTO_SCANNER_PWCLI" type "Playwright"
"$CRYPTO_SCANNER_PWCLI" press Enter
"$CRYPTO_SCANNER_PWCLI" screenshot
```

If the user prefers a global install, this is also valid:

```bash
npm install -g @playwright/cli@latest
playwright-cli --help
```

## Core workflow

1. Open the page.
2. Snapshot to get stable element refs.
3. Interact using refs from the latest snapshot.
4. Re-snapshot after navigation or significant DOM changes.
5. Capture artifacts (screenshot, pdf, traces) when useful.

Minimal loop:

```bash
"$CRYPTO_SCANNER_PWCLI" open https://example.com
"$CRYPTO_SCANNER_PWCLI" snapshot
"$CRYPTO_SCANNER_PWCLI" click e3
"$CRYPTO_SCANNER_PWCLI" snapshot
```

## When to snapshot again

Snapshot again after:

- navigation
- clicking elements that change the UI substantially
- opening/closing modals or menus
- tab switches

Refs can go stale. When a command fails due to a missing ref, snapshot again.

## Recommended patterns

### Form fill and submit

```bash
"$CRYPTO_SCANNER_PWCLI" open https://example.com/form
"$CRYPTO_SCANNER_PWCLI" snapshot
"$CRYPTO_SCANNER_PWCLI" fill e1 "user@example.com"
"$CRYPTO_SCANNER_PWCLI" fill e2 "password123"
"$CRYPTO_SCANNER_PWCLI" click e3
"$CRYPTO_SCANNER_PWCLI" snapshot
```

### Debug a UI flow with traces

```bash
"$CRYPTO_SCANNER_PWCLI" open https://example.com --headed
"$CRYPTO_SCANNER_PWCLI" tracing-start
# ...interactions...
"$CRYPTO_SCANNER_PWCLI" tracing-stop
```

### Multi-tab work

```bash
"$CRYPTO_SCANNER_PWCLI" tab-new https://example.com
"$CRYPTO_SCANNER_PWCLI" tab-list
"$CRYPTO_SCANNER_PWCLI" tab-select 0
"$CRYPTO_SCANNER_PWCLI" snapshot
```

## Wrapper script

The wrapper script uses `npx --package @playwright/cli playwright-cli` so the CLI can run without a global install:

```bash
"$CRYPTO_SCANNER_PWCLI" --help
```

Prefer the wrapper unless the repository already standardizes on a global install.

## References

Open only what you need:

- CLI command reference: `references/cli.md`
- Practical workflows and troubleshooting: `references/workflows.md`

## Guardrails

- Always snapshot before referencing element ids like `e12`.
- Re-snapshot when refs seem stale.
- Prefer explicit commands over `eval` and `run-code` unless needed.
- When you do not have a fresh snapshot, use placeholder refs like `eX` and say why; do not bypass refs with `run-code`.
- Use `--headed` when a visual check will help.
- When capturing artifacts in this repo, use `output/playwright/` and avoid introducing new top-level artifact folders.
- Default to CLI commands and workflows, not Playwright test specs.

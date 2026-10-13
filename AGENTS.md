# Crypto-scanner project instructions

Read the current code and tests before changing behavior. Preserve user edits
and keep changes within the requested scope. Use relevant `.agents/skills/`
on demand; do not load the full catalog for each task.

## Trading and research constraints

- Preserve single-entry positions, no DCA, sizing/risk caps and capital conservation.
- Keep paper/replay research separate from live exchange execution. Repository work
  does not authorize placing orders or using production credentials/databases.
- Keep expensive research, model training and skill orchestration outside the quote
  and order processing path. Measure latency before claiming an improvement.
- Validate fees, funding, slippage, timestamp ordering and out-of-sample evaluation
  when changing trading/research logic. Passing software tests does not establish
  profitability. Report incomplete roadmap items using current evidence.

## Native Codex roles

Project-native profiles are in `.codex/agents/*.toml`: `tech_lead`, `architect`,
`engineer`, `reviewer_qa`, `knowledge_curator`. The primary thread coordinates
them. Use actual role threads when the user requests a team or explicitly invokes
`$crypto-company`; a small task can remain in the primary thread. Do not represent
a single-agent response as work performed by five independent agents.

Read [the native role guide](docs/CODEX_AGENTS.md) for activation and responsibilities.
The `$crypto-company` skill in `.agents/skills/crypto-company/SKILL.md` defines the
phased workflow. Plan before dependent writes, assign nonoverlapping file scopes,
keep at most three subagent threads open, and close finished threads after collecting
their results. Child roles do not recursively spawn or publish changes.

Native model settings inherit from the active Codex session. Do not copy model
aliases, API providers or secrets from Antigravity configuration into native files.
Parent runtime permissions take precedence over the role sandbox defaults. Reviewer
write access permits test artifacts; it is not permission to rewrite application code.

## Verification and delivery

Run targeted checks appropriate to the change and required CI. Use temporary data
for tests. Explain the change, observed results, limitations and completed/pending
work. Honor commit/push authorization already provided in the session; request no
repeat approval for authorized work. The primary thread handles integration and Git.

After editing managed `.agents/` files, synchronize the toolkit:

```bash
python .agents/scripts/dependency_graph.py
python .agents/scripts/generate_manifest.py
python .agents/scripts/dependency_graph.py --check
python .agents/scripts/generate_manifest.py --check
python .agents/scripts/validate_kit.py
```

For native agent configuration, use Python 3.11+:

```bash
python .agents/scripts/check_codex_agents.py
```

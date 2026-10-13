---
name: crypto-research-skills
version: 1.0.0
priority: P0
trigger: model_decision
description: Apply when selecting imported skills or developing, researching, testing or optimizing crypto-scanner-v4, especially P9-P11.
---

# Crypto-scanner research skills

Read the [project skill guide](../../docs/AGENT_SKILLS.md), then load only the skills needed for the current task. Read their referenced files when needed. Preserve the source commits and local adaptation records in [upstream.lock.json](../skills/upstream.lock.json).

The current user request, its scope and existing authorization govern the work. An imported workflow's generic confirmation step does not cancel an authorization already given. Ask only for missing decisions that materially block the requested work. Imported tool names and model aliases do not create unavailable capabilities or grant permissions.

## Project constraints

- Preserve single-entry trading without DCA, closed-candle causality, fresh execution quotes, contract-aware sizing and existing hard risk/capital limits.
- Develop and evaluate in paper/shadow scope unless a separate request explicitly authorizes another mode. Never silently increase leverage or risk to improve reported results.
- For P9, compare independent funded paper portfolios on the same arrival-ordered opportunity/feed stream. Include fees, slippage and funding without double-counting spread. Prespecify the hypothesis, cost assumptions, holdout and sampling units; model time dependence and simultaneous correlated assets.
- For P10, record successful and failed trials, use paired comparisons and uncertainty, and check feature ablations and interactions. Do not treat SHAP as evidence of causality or a profitable strategy.
- For P11, measure quote-path latency and queue backlog before changing scheduling. Keep training, LLM calls, reporting and research outside the critical market-data/execution path.
- Use isolated research environments for optional scientific examples. A skill import does not require installing every upstream library into the trading process.
- Report structural checks, script execution, browser testing and strategy validation separately, with actual evidence for each claim.

Use the repo-local `playwright` wrapper, the existing `tdd-workflow`, and `superpowers-systematic-debugging` when its full references are needed. Preserve the existing `systematic-debugging` skill and company workflows.

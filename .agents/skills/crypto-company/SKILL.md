---
name: crypto-company
description: Coordinate the crypto-scanner project's five native Codex roles for scoped implementation, independent review and verified project learning. Use when the user explicitly invokes $crypto-company or asks the native company team to audit or update this repository.
when_to_use: Explicit native company-team audit, implementation or review request in crypto-scanner.
allowed-tools: Read, Grep, Glob, Bash, Edit, Write, Agent
version: 1.0.0
---

# Crypto Company

Read repository-root `AGENTS.md` and `docs/CODEX_AGENTS.md`. Treat those paths
and `.codex/agents/` as project paths, not paths relative to this skill directory.
Honor the current user's task and existing authorization. Use only capabilities
the host actually exposes.

## Coordinate native role threads

1. Inspect the current Git state, requested scope and verification needs. Load
   only task-relevant domain skills. Treat roadmap completion as something to
   verify from the current implementation, not from the roadmap title.
2. Request the actual custom role `tech_lead` to produce acceptance criteria,
   file ownership, dependencies and verification. Collect its result and close
   its thread before the next phase. Keep the primary thread as coordinator.
3. For a cross-module change, request `architect` to inspect dependencies and
   interfaces. An initial `reviewer_qa` audit can run concurrently if it only
   reads independent material or uses isolated test artifacts. Await required
   design results before starting dependent implementation.
4. For changes, request `engineer` with explicit assigned files and acceptance
   criteria. Split implementation among Engineer threads only when their writes
   do not overlap. Never run two writers over the same source, memory or registry
   files. Skip Engineer for read-only audits.
5. Start a fresh `reviewer_qa` thread for independent final verification. Supply
   the task, actual diff and relevant raw test output; require it to inspect and
   run checks rather than accept the implementer's verdict. Return confirmed
   findings to Engineer for repair. After two failed repair cycles, reassess or
   split the work and continue within the authorized scope.
6. After verification, request `knowledge_curator` only if durable lessons or
   documentation updates are warranted. Supply verified artifacts and assign
   documentation/memory scope. Run it after other managed-file writers finish;
   synchronize the toolkit registry again after final integration.
7. Collect results, close finished threads and perform final integration and
   required checks in the primary thread. Commit/push only within authorization
   already given by the user. Report completed work, pending work, observed
   checks, remaining risks and the next useful step.

Respect the project limit of three open subagent threads, excluding the primary
thread. Finished-but-open threads consume slots, so close them after collecting
results. Do not recursively spawn from role threads or substitute built-in agent
types while claiming they are the registered custom roles.

If the host cannot load or spawn the custom roles, state that limitation and
continue only the user's authorized work as an explicitly identified single-agent
workflow. Do not fabricate delegation or successful native runtime validation.

Preserve single-entry/no-DCA, risk limits and isolated paper/research data.
Project memory updates are documented learning, not automatic model retraining.
Software verification does not establish trading profitability.

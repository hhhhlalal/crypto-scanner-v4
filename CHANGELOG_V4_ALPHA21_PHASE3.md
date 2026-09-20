# Alpha.21 — Phase 3: incremental governance refactor

Current version: `4.0.0-alpha.21.9-policy-governance-kernel`.
This is the single changelog for Phase 3; later steps append here.
Phase 1 and Phase 2 merged before this work (PR #26 CI successful).

## 3.1a — kernel plus policy migration

- Compare all four governance/registry modules in
  [the extraction review](docs/reviews/2026-09-20-governance-kernel.md).
- Add artifact-independent callbacks for gate/validation/publication order,
  transactional state-and-audit order, and rollback target validation.
- Migrate only policy_governance.py and policy_registry.py. Transaction owners,
  SQL, epoch checks, validation order, thresholds, errors and report/event formats
  stay unchanged. No original module deleted. Model migration is a separate PR.
- Add failure-injection coverage for audit rollback, invalid promotion stages,
  corrupt artifacts and early gate failures.

Unchanged: signal/score/confluence, entry/exit, paper capital, model files,
research/holdout selection, DB schema, model governance and deployment settings.
Policy and model have different audit guarantees; the kernel does not silently
seal policy audit or upgrade its rollback checks. No performance/PnL claim.

Validation: 470 Python tests plus 66 subtests pass (including all prior policy
and model tests); 7 JavaScript tests pass; 112 Python files compile cleanly.
Both CLI versions match VERSION.txt; JavaScript syntax and git diff --check pass.
A deterministic before/after comparison of register/canary/champion followed by
restart rollback or monitoring completion yields identical reports and registry
snapshots (80,144 serialized bytes). CI results are tracked on the PR.
Phase 3.1b and 3.2–3.4 are not part of this PR.
VERSION.txt remains the single version source.

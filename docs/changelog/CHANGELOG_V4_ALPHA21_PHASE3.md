# Alpha.21 — Phase 3: incremental governance refactor

Current version: `4.0.0-alpha.21.13-lab-lifecycle`.
This is the single changelog for Phase 3; later steps append here.
Phase 1 and Phase 2 merged before this work (PR #26 CI successful).

## 3.1a — kernel plus policy migration

- Compare all four governance/registry modules in
  [the extraction review](../reviews/2026-09-20-governance-kernel.md).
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


## 3.1b — model migration after policy CI passed

PR #27 policy CI is successful on Ubuntu Python 3.10/3.13 and Windows 3.13
(commit 233af069); this is a separate dependent PR, not a combined migration.

- ModelRegistry.write_conn uses publish_with_audit. Seal, timestamp, SQL,
  event payload, return value and enclosing registry transaction remain intact.
- ModelGovernance._rollback uses restore_target. Missing-target error, bundle
  integrity checks, phase/reason, return contract and trial cleanup stay intact.
- Model promotion gates stay in the model adapter: a failed gate returns
  promotion_blocked, whereas policy raises. No artificial exception translation
  or shared phase names. All model publications flow through registry write_conn.
- Keep original files and the kernel/policy implementation unchanged.
- Failure-injection tests cover audit INSERT failure in promotion and rollback,
  monitor resume after failed publication, invalid targets, sealed event/state
  equivalence and the original unsealed local rollback return value.

Unchanged: artifact freezing and hashes, immutable audit triggers, shared lock,
trial/evidence identities, historical/health gates, training, signal/score,
entry/exit, allocation, schema and holdout. Registry and trial ledger remain
separate transactions; kernel does not claim cross-database atomicity.
Validation: 474 Python tests and 66 subtests pass, including all existing model
and policy cases; 7 JavaScript tests pass; 112 Python files compile cleanly.
Both CLIs match VERSION.txt; JS syntax and git diff --check pass. CI results are
recorded on the separate model PR. No work on 3.2–3.4 in this PR.


## 3.2 — config package, public API preserved

- Replace config.py with config/base.py, config/labs.py, config/governance.py
  and config/__init__.py. Copy class bodies/constants/comments; do not retune.
- Base holds exchange/universe/TA/consensus, scanner and operating settings.
  Labs holds lab/evaluation/research settings. Governance holds policy,
  economic model gate settings and forward trial settings.
- Package init retains dotenv loading, all old imports (including the private
  leverage parser), singleton construction and validation in original order.
  Submodules contain definitions, not duplicate singleton instances.
- PaperTracker.validate imports its two singleton dependencies from the package
  at call time. Class import addresses remain config.ClassName for pickle
  compatibility; submodule exports refer to those same class objects.
- No existing from-config caller changed. New tests check all existing imports,
  class/singleton/pickle identity, invalid environment startup and real CLI.

Unchanged: environment names/defaults, validation rules, mutable default
factories, trading/research/governance behavior, model artifacts and DB schema.
Before/after comparison: 84 exports covering constants, class field/type
signatures and 38 singleton values serialize identically (39,875 bytes).
Validation: 481 Python tests + 66 subtests and 7 JavaScript tests pass; 116
Python files compile cleanly. Both CLI versions match VERSION.txt; JS syntax
and git diff --check pass. CI is tracked in the config PR. No changelog
migration or lab lifecycle changes (3.3/3.4) are included here.


## 3.3 — preserve and organize historical changelogs

- Restore pre-deletion files from f521604ce0cacecf379ad9eb00e1df1c0765c108.
- Combine the eight requested V3 changelogs in root V3_HISTORY.md with a table
  of contents. Every original file's byte sequence is retained as one section.
- Restore Alpha.1–20 and architecture audit byte-for-byte in docs/changelog/;
  move the current Alpha.21 / Phase 2 / Phase 3 files there too.
- Update README links and relative links in moved documents, add history index.

No runtime/config/strategy/entry/exit/research behavior changed. VERSION.txt is
still the only version source. Other deleted documents outside the requested
changelog list are not reconstructed as part of this step. Validation recorded
in PR: source hash preservation, V3 content preservation and links. Local: 481
Python tests + 66 subtests, 7 JavaScript tests pass; 116 Python files compile
cleanly, both CLI versions match VERSION.txt. Lab lifecycle (3.4) is separate.


## 3.4 — explicit lab lifecycle and review receipts

- Define active/rejected/retired in [LAB_LIFECYCLE](../LAB_LIFECYCLE.md).
  Rejected requires three properly separated, pre-registered holdout cycles with
  negative CI upper bounds after gates; data starvation is a retirement review,
  not statistical rejection. Review after 90 days, no automatic expiry.
- Add lifecycle.status/scope/revision metadata to entry/exit/execution/regime,
  session-breakout and macro-correlation reports. Keep original status/verdict,
  schema shape, measurements and cached/frozen report JSON unchanged on reads.
- CLI lab-lifecycle reads or records operator decisions with reason/references
  and expected revision. State and per-revision receipt share one transaction;
  stale writers and reactivation of closed studies are rejected.
- CLI validates references and state transitions, not CI correctness or evidence
  independence. This is explicitly operator_review, not automated adjudication.
- No module archived, no lab rejected/retired on the user's DB. No scheduler,
  signal/score, policy/model, entry/exit, allocation or holdout changes. Existing
  learning_metadata schema reused; receipts are application append-only, not
  tamper-proof against direct DB edits. Write-only report sinks use default active.

Verification: 493 Python tests + 66 subtests and 7 JavaScript tests pass;
118 Python files compile cleanly, JS syntax/links/git diff --check pass, and
both CLI versions match VERSION.txt. Twelve new lifecycle cases cover all six
real report paths, legacy caches, CAS concurrency, failures in both transaction
writes, invalid records/references and CLI. The existing dashboard exact-output
test now requires old fields to remain identical and asserts the new annotation.
CI status is recorded on the separate PR.

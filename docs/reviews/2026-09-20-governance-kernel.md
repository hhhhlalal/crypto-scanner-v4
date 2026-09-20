# Phase 3.1 — comparison before extracting the policy kernel

Base: main after PR #26, 5c3e965; Phase 1 and Phase 2 are merged, PR #26 CI successful.
Read in full: learning/policy_governance.py, learning/policy_registry.py,
learning/model_governance.py, learning/model_bundles.py.

## Common sequence versus domain-specific behavior

| Concern | Policy | Model | Extraction decision |
| --- | --- | --- | --- |
| Candidate | Frozen parameter/scenario JSON, content ID; idempotent registration | Copied fill/profit files plus metadata and hashes; frozen bundle, enrolled trial | Keep artifact construction/identity in adapters |
| Evidence | Recomputed paired execution evidence under transaction; current epoch, assignment and backlog gates | Sealed prospective trial reports, immutable evidence lookup, historical gate and feed health | Share evaluate → require eligibility → validate artifacts → publish ordering only; no shared thresholds or gate formula |
| State machine | idle → shadow → canary → monitoring → idle; manual promotions | trial → monitoring, rejected, monitor_complete, rolled_back, stopped; automatic shadow promotion | Keep distinct phases, decisions, error messages, return/report formats |
| Pointer and audit | Learning DB state row, conditional epoch increment, event with before-state | Separate registry DB, sealed full state plus immutable-trigger audit | Share synchronous write-state → append-event ordering, using caller's existing transaction |
| Rollback | idle no-op; previous champion in monitoring, current champion in canary; check target row exists | Previous bundle; full manifest/file validation; rolled_back state; trial cleanup | Share validate-target → publish ordering only; adapters choose target and validation strength |
| Concurrency | BEGIN IMMEDIATE plus stale-worker epoch check | Registry transaction shared with trainers and CLI; scoped trial identities | Keep transaction ownership, lock scope, timeout and race defenses unchanged |

## Scope of this first PR

`governance_kernel.py` contains only three synchronous callback helpers:
`gated_transition`, `publish_with_audit`, `restore_target`. It imports no config,
SQL, model code, or clock. It never catches errors, commits, retries, or loads
cached evidence. The caller must keep the callbacks in its existing transaction
and allow exceptions to escape, so audit failure rolls back the pointer too.

Policy promotion, registry state changes and rollback use these helpers. Public
APIs, SQL, phase/epoch logic, event fields, gate order and messages remain the
same. Initial registration/ensure and replay/enrollment remain policy-specific.
The original four modules stay in place; model modules are not modified here.
A second PR may migrate the model after this policy migration is green.

## Important differences that must not be disguised by the abstraction

Policy audit is append-only by application convention, but is not sealed with
model-style fingerprints or protected by model audit triggers. This refactor
must not claim identical audit guarantees or add schema changes silently.
Similarly, policy rollback checks existence, while model rollback validates
bundle contents. Strengthening policy rollback would be a separate behavior
change, not part of this refactor.

The kernel does not itself make arbitrary callbacks atomic. Atomicity comes
from each adapter's enclosing SQLite transaction. Existing caller concurrency
checks and epoch predicates are preserved, including their current behavior.
There is no claim of reduced runtime or improved trading performance; this
first migration adds a small abstraction boundary for the subsequent model PR.

## Validation

Existing policy/model tests plus failure-injection tests cover gate order,
artifact failure after passed gates, invalid stages, and audit failures during
register/promote/rollback. For those write failures, artifact rows, state,
epoch and audit rows must all match their pre-operation snapshots. Existing
policy tests cover full lifecycle, stale workers, competing registrations,
prospective enrollment, corrupt candidates, restart rollback and paper isolation.
Full-suite and CI results are recorded in the Phase 3 changelog and PR.


## Follow-up 3.1b — model adapter (separate PR)

Started only after the full policy suite and PR #27 CI passed. ModelRegistry now
uses publish_with_audit; ModelGovernance rollback uses restore_target. The model
keeps its prospective/historical/health gate orchestration because a failed gate
is a normal promotion_blocked result, not the ValueError contract used by policy.
Forcing it through the policy-style raising callback would add control-flow
exceptions without removing domain logic. All successful model publications
still share the state/audit sequence via ModelRegistry.write_conn.

Sealing happens once, before pointer write, as before. write_conn returns the
sealed state; _rollback still returns its local, unsealed updated state. Model
transactions/triggers and artifact validation remain in their original modules.

Trial creation uses the learning DB, while model pointer/audit use the registry
DB. Audit failure must roll back the pointer/audit, but cannot undo a monitor
already started in the separate DB. The existing resume_existing behavior reuses
that monitor on retry; new fault-injection coverage verifies identity and window
are preserved. This migration does not promise a cross-database transaction.

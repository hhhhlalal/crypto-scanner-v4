"""Shared transition ordering, independent of artifact and registry schemas.

Callers own the transaction/lock, state-machine rules, evidence identity,
artifact checks and audit encoding. These helpers never commit, retry, catch
failures, or manufacture evidence. All callbacks run synchronously under the
caller's existing transaction; exceptions must escape it to roll back writes.
"""
from __future__ import annotations

from typing import Callable, TypeVar

Evidence = TypeVar('Evidence')
State = TypeVar('State')
Artifact = TypeVar('Artifact')


def gated_transition(*, evaluate: Callable[[], Evidence],
                     require_eligible: Callable[[Evidence], None],
                     validate_artifacts: Callable[[], None],
                     publish: Callable[[Evidence], State]) -> State:
    """Re-evaluate evidence, enforce gates, validate artifacts, then publish.

The adapter must reject an ineligible report by raising, rather than returning
False. Stage/scope checks belong before this call. The exact evaluated object
is passed to publication so the audit records the evidence used at the gate.
    """
    evidence = evaluate()
    require_eligible(evidence)
    validate_artifacts()
    return publish(evidence)


def publish_with_audit(*, write_state: Callable[[], State],
                       append_event: Callable[[State], None]) -> State:
    """Write pointer/state and append audit in the caller's single transaction.

This ordering helper does not itself provide atomicity. Neither callback may
commit or write outside that transaction. Audit failure must propagate.
    """
    state = write_state()
    append_event(state)
    return state


def restore_target(target: Artifact, *, validate: Callable[[Artifact], None],
                   publish: Callable[[Artifact], State]) -> State:
    """Validate the adapter-selected rollback target before changing pointers.

Target selection, missing-target errors, idle no-ops and artifact validation
strength remain domain-specific. Rollback never requires a promotion gate.
    """
    validate(target)
    return publish(target)

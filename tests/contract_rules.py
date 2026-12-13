"""Rule fixtures that capital-eligibility-v3 (giai đoạn A, R9) can confirm.

A contract rule only funds paper capital when every contract field is present
and positive, it names a source and it was received and in force before the
decision (``rule_at``). Fixtures written before v3 left out the minimum
notional, the source and the times. ``known_rule`` states them explicitly: the
rule was captured at epoch 0 by ``fixture`` and, unless a test sets its own,
the minimum notional is 0.01 USDT, below every order these fixtures place, so
their scenarios are unchanged. A test about minimums sets ``min_notional``.
"""

KNOWN_AT = dict(source="fixture", event_ms=0, received_ms=0, effective_at_ms=0)


def known_rule(**fields):
    return {"min_notional": 0.01, **KNOWN_AT, **fields}

"""Rule fixtures that capital-eligibility-v3 (giai đoạn A, R9) can confirm.

A contract rule only funds paper capital when every contract field is present
and positive, it names a source and it was received and in force before the
decision (``rule_at``). Fixtures written before v3 left out the minimum
notional, the source and the times. ``known_rule`` states them explicitly: the
rule was captured at epoch 0 by ``fixture`` and, unless a test sets its own,
the minimum notional is 0.01 USDT, below every order these fixtures place, so
their scenarios are unchanged. A test about minimums sets ``min_notional``.

capital-eligibility-v4 (giai đoạn A.1) also needs the rule to name its own
contract, and the gate compares that name with the trade's. ``for_contract``
states it explicitly for the fixture's contract; nothing in the product fills a
missing name in.
"""

KNOWN_AT = dict(source="fixture", event_ms=0, received_ms=0, effective_at_ms=0)


def known_rule(**fields):
    return {"min_notional": 0.01, **KNOWN_AT, **fields}


def for_contract(rule, symbol, exchange="binance"):
    """The same rule, stating the contract it was captured for.

    A rule that already names a contract keeps it, so a test can pass the rule
    of another venue or symbol through the same fixture.
    """
    return {"exchange": exchange, "symbol": symbol, **rule}

"""Standalone A acceptance probe. Run on the target commit with python -m tests.a2_phase_a_audit."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from learning.research.capital_levels import basket_leg_check
from tests import test_p9_portfolio_replay as p
from tests.test_r9_capital_rules import FULL


def cases():
    rule = dict(FULL, symbol="BTC/USDT", exchange="binance", event_ms=p.STAMP-1,
                received_ms=p.STAMP, effective_at_ms=p.STAMP-1)
    yield "step_only", {"quantity_step": .01}
    yield "no_source", dict(rule, source="")
    yield "late", dict(rule, received_ms=p.STAMP+1)
    yield "expired", dict(rule, valid_until_ms=p.STAMP)
    yield "wrong_symbol", dict(rule, symbol="ETH/USDT")
    yield "no_depth", rule
    yield "control", rule


def audit(path):
    for side in ("LONG", "SHORT"):
        for case, rule in cases():
            setup = p.setup()
            if side == "SHORT":
                setup["plan"].update(side=side, stop_loss=101, take_profit=98)
            setup["metadata"]["execution_rules"] = rule
            if case == "no_depth":
                setup["metadata"].update(ask_depth_notional=None, bid_depth_notional=None)
            events = [setup, p.quote(100, 1000), p.quote(setup["plan"]["take_profit"], 2000)]
            symbol = setup["symbol"]
            for capital in (2, 10, 50, 100):
                locked = p.contract(events)
                locked["configs"]["portfolio"]["initial_balance_usdt"] = capital
                leg, = basket_leg_check(capital, {symbol: 100}, {symbol: rule},
                                        as_of_ms=p.STAMP)["legs"]
                report = p.replay(path, events, name=f"{side}_{case}_{capital}", locked=locked)
                for name, branch in report["branches"].items():
                    fills = branch["metrics"]["funded_fills"]
                    errors = []
                    if case != "control" and fills:
                        errors.append("funded_invalid_input")
                    if case == "control" and capital == 100 and fills != 1:
                        errors.append("missing_positive_control")
                    if case not in ("control", "no_depth") and leg["tradeable"]:
                        errors.append("basket_accepted_invalid_rule")
                    if not branch["money_reconciliation"]["ok"]:
                        errors.append("money_reconciliation")
                    yield dict(side=side, capital_usdt=capital, case=case, branch=name,
                               funded_fills=fills, basket_reason=leg["reason"], errors=errors)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        rows = list(audit(Path(tmp)))
    failed = [row for row in rows if row["errors"]]
    print(json.dumps(dict(checks=len(rows), failed=len(failed), mismatches=failed), indent=2))
    raise SystemExit(int(bool(failed)))

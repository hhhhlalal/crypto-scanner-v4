"""Offline A comparison. Run this same file against both checkouts using PYTHONPATH."""
import json
import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import patch

import pandas as pd

from config import PAPER_PORTFOLIO as P, TRADE_LIFECYCLE as A
from learning.paper_trade_tracker import PaperTradeTracker
from learning.portfolio import account_ledger
from learning.store import LearningStore
from scoring.setup_finalizer import finalize_setup_score
from tests.test_p05_partial_quantity import NOW, RULES, for_contract
from tests.test_rr_guard import _plan, _score

IV = 900000


def verify_config():
    A.validate()
    if (A.policy_version, A.min_net_risk_reward, A.wave_min_zone_atr, A.require_retest_confirmation,
        A.partial_tp_r, A.partial_tp_fraction) != ("rr-adaptive-exit-v1", 1.2, .1, True, .8, .5):
        raise ValueError("Expected frozen Alpha.37 A settings")
    if not (P.enabled and P.initial_balance_usdt == 100 and 0 < P.risk_per_trade_pct <= 1
            and 0 < P.max_margin_per_trade_pct <= 2.2 and 0 < P.max_depth_participation_pct <= 1
            and P.require_rules_and_depth_for_capital and P.require_closed_1m_for_capital):
        raise ValueError("Unexpected PAPER risk or eligibility settings")


def replay(path, offset, count):
    verify_config()
    with closing(LearningStore(str(path))) as store:
        tracker = PaperTradeTracker(store)
        for i in range(offset, offset+count):
            direction = 1 if i % 2 == 0 else -1
            start = NOW + 96*i*IV
            side = "LONG" if direction == 1 else "SHORT"
            score = finalize_setup_score(_score(_plan(100, 100-2*direction, 100+3*direction, .15, side)), None)
            symbol = score.symbol
            score.liquidity = Obj(ask_notional=1e6, bid_notional=1e6, spread_bps=1.)
            bundle = Obj(as_of_ms=start+3000, execution_rules=for_contract(RULES, symbol), max_leverage=20)
            ta = Obj(as_of_ms=start, per_tf={"15m": Obj(event_time_ms=start-IV)})
            with patch("learning.tracking.setup_registration._now_ms", return_value=start+5000):
                tracker.register_setups(exchange="binance", setups=[score], strategy_version="swing-v1",
                                        timeframe="15m", ta_by_symbol={symbol: ta}, universe={symbol: bundle})
            values = [[100-.3*direction, 101., 99., 100., 10.]]*3
            values.extend([[100., 104. if direction == 1 else 101., 99. if direction == 1 else 96.,
                            100+3*direction, 10.]]*45)
            frame = pd.DataFrame(values, index=pd.to_datetime([start+j*IV for j in range(48)], unit="ms", utc=True),
                                 columns=["open", "high", "low", "close", "volume"])
            store.append_bars("binance", symbol, "15m", frame)
            tracker.update_active(now_ms=start+49*IV)
        with store._connect() as db:
            if not account_ledger.reconcile(db, tracker.portfolio.account_id)["ok"]:
                raise ValueError("Unreconciled PAPER balance")
            return {table: [tuple(row) for row in db.execute(f"SELECT {columns} FROM {table} ORDER BY rowid")]
                    for table, columns in {
                        "paper_trades": "paper_trade_id,side,status,actual_entry_price,fill_time_ms,exit_price,"
                                        "exit_time_ms,stop_loss,take_profit_1,take_profit_2,partial_tp_r,net_r",
                        "paper_portfolio_positions": "paper_trade_id,quantity,allocation_status,net_pnl_usdt",
                        "paper_account_ledger": "paper_trade_id,kind,leg,amount_usdt,occurred_at_ms",
                        "paper_signal_decisions": "intent_id,signal_decided_at_ms,side,outcome,reason,paper_trade_id",
                        "paper_accounts": "realized_balance_usdt",
                        "paper_rr_opportunities": "intent_id,outcome,snapshot_json",
                    }.items()}


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--observe", action="store_true")
    options = cli.parse_args()
    os.environ.pop("PAPER_OBSERVATION_PATH", None)
    with TemporaryDirectory() as tmp:
        if options.observe:
            os.environ["PAPER_OBSERVATION_PATH"] = str(Path(tmp)/"observer.db")
        result = replay(Path(tmp)/"isolated.db", 0, 10)
        if options.observe:
            from learning.capture import paper_observer
            paper_observer.flush()
            if len(list(paper_observer.read(os.environ["PAPER_OBSERVATION_PATH"], "wave"))) != 10:
                raise ValueError("Missing observations")
        if len(result["paper_trades"]) != 10 or sum(r[2] == "CLOSED" for r in result["paper_portfolio_positions"]) != 10:
            raise ValueError("Expected ten funded closes")
        print(json.dumps(result, sort_keys=True))

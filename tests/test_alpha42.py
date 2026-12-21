import sqlite3
from contextlib import closing
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from learning.evaluation.paper_observations import H12, funnel, r6
from learning.wave.optimizer.entry import BAR, freeze_levels
from tests.test_optimizer_entry import T


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_pivot_and_direction_are_independent_of_appended_bars(side):
    start = T - 36 * BAR
    f = pd.DataFrame(
        {"low": [9, 8, 7, 8, 9] + [9] * 100, "high": [11, 12, 13, 12, 11] + [11] * 100},
        index=pd.to_datetime(
            [start + j * BAR for j in range(105)], unit="ms", utc=True
        ),
    )
    f["ingested_at_ms"] = [start + (j + 1) * BAR + 10 for j in range(len(f))]
    higher = f.iloc[:1].copy()
    higher.attrs["paper_received_ms"] = T + 10
    ta = NS(per_tf={"4h": NS(event_time_ms=T - 16 * BAR, trend_sub_score=70)})

    def snapshot(frame):
        return freeze_levels(
            ta,
            NS(ohlcv={"15m": frame, "4h": higher}),
            NS(side=side),
            T,
            "15m",
            decided_at_ms=T + 10,
        )

    before = snapshot(f.iloc[:36])
    assert before["pivots"] == {"low": 7, "high": 13} and before["trend_4h"] == 70
    f.iloc[36:, 0] = 1
    assert snapshot(f) == before
    f.iloc[34, 2] = T + 11
    assert snapshot(f)["pivots"] == {}
    higher.attrs["paper_received_ms"] = T + 11
    assert "trend_4h" not in snapshot(f)


@pytest.mark.parametrize(
    "side,price,up,correct,beats",
    [
        ("LONG", 101, 1, 1, 0),
        ("SHORT", 101, 1, 0, 1),
        ("SHORT", 99, 0, 1, 1),
        ("LONG", 100, 0, 0, 0),
    ],
)
def test_direction_and_price_targets_are_distinct(side, price, up, correct, beats):
    def scan(t, first, second):
        return {
            "rows": [
                {
                    "symbol": s,
                    "verdict": v,
                    "invalid": None,
                    "side": side,
                    "price": p,
                    "asset": "COIN",
                    "close_ms": t,
                    "received_ms": t + 10,
                    "decision_ms": t + 20,
                    "atr_bucket": 1,
                    "score": 5,
                    "atr": 1,
                }
                for s, v, p in (("X", side, first), ("Y", "NEUTRAL", second))
            ]
        }

    a, b = scan(T, 100, 100), scan(T + H12, price, 102)
    samples = []
    labels = r6([b, a], examples=samples)["labels_by_side"][side]
    assert samples[0][-1] == labels["price_up"] == up
    assert (
        labels["direction_correct_rate"] == correct
        and labels["beats_neutral_rate"] == beats
    )
    b["rows"][1]["received_ms"] += 11
    missing = r6([a, b])["labels_by_side"][side]
    assert missing["matched"] == 0 and missing["beats_neutral_rate"] is None
    assert missing["priced"] == 1 and missing["candidates"] == 2


def test_funnel_attributes_each_registration_once_and_respects_cutoff():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
          CREATE TABLE paper_trades(paper_trade_id,entry_touch_time_ms,confirmation_time_ms,fill_time_ms,
              exit_time_ms,status,terminal_known_at_ms,require_retest_confirmation,strategy_type);
          CREATE TABLE paper_portfolio_positions(paper_trade_id,allocation_status,opened_at_ms,created_at_ms);
          INSERT INTO paper_trades VALUES
            ('a',NULL,NULL,NULL,4,'NO_FILL_EXPIRED',5,1,'WAVE'),
            ('b',1,NULL,NULL,4,'NO_CONFIRMATION_EXPIRED',5,1,'WAVE'),
            ('c',1,2,3,4,'TP',5,1,'WAVE'),('d',1,2,3,4,'SL',5,1,'WAVE'),
            ('e',1,2,3,4,'SL',6,1,'WAVE');
          INSERT INTO paper_portfolio_positions VALUES
            ('c','CLOSED',3,3),('c','OPEN',3,3),('d','REJECTED_EXCHANGE_RULES',3,3);
        """)
        rows = [
            {
                "decision_ms": 1,
                "intent_id": k,
                "outcome": "registered",
                "side": "LONG" if k == "a" else "SHORT",
            }
            for k in "abcdefc"
        ]
        rows.append(
            {
                "decision_ms": 1,
                "outcome": "blocked_active",
                "reason": "occupied",
                "side": "SHORT",
            }
        )
        result = funnel([{"rows": rows}], db, end=6)
        assert result["stages"]["before_filter"] == 8 and result["registered_ids"] == 6
        assert result["outcomes"] == {
            "no_touch": 1,
            "no_confirmation": 1,
            "funded": 1,
            "not_funded": 1,
            "pending_or_unknown": 1,
            "missing_trade": 1,
        }
        assert result["by_side"]["LONG"]["outcomes"] == {"no_touch": 1}
        assert result["reasons"] == {"occupied": 1}

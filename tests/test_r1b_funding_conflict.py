"""Appendix B of docs/reviews/agent-trao-doi.md (R1b-1): two sources disagree on one
BTC settlement; paper, labels and rule research must all treat it as unknown."""
import numpy as np
import pandas as pd

from learning.storage.datasets import attach_realized_funding, realized_funding_between
from learning.research.rule_portfolio import evaluate_rules, load_panel, rule_weights
from learning.store import LearningStore


def test_conflicting_funding_never_certifies_go(tmp_path):
    store = LearningStore(str(tmp_path / "funding.db"))
    day, hour = 86_400_000, 3_600_000
    t = 1_735_689_600_000
    idx = t + np.arange(400) * day
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    symbol = "BTC/USDT:USDT"
    bars = pd.DataFrame(dict(open=price, high=price, low=price, close=price, volume=1.0),
                        index=pd.to_datetime(idx, unit="ms", utc=True))
    store.append_bars("binance", symbol, "1d", bars)
    start = int(idx[310])

    def rate(ms, value):
        return dict(funding_time_ms=ms, funding_rate=value, mark_price=100.,
                    funding_interval_hours=8)

    store.append_funding_rates("binance", symbol,
        [rate(t + i * 8 * hour, .0001) for i in range(3 * 401 + 1)], source="fixture1")

    def measure():
        row = dict(exchange="binance", symbol=symbol, start=start, end=start + day,
                   funding_interval_hours=8)
        attach_realized_funding(store, [row], "start", "end")
        paper = realized_funding_between(store, "binance", symbol, start, start + day, 8)
        assert paper == row["realized_funding_rate_sum_long"]
        close, fund = load_panel(store, "binance", [symbol], "1d")
        params = {"lookback": 20}
        assert rule_weights("tsmom", params, close, fund).iloc[309, 0] > 0
        out = evaluate_rules(close, fund, split_ms=int(idx[200]), bar_ms=day,
                             grid={"tsmom": [params]})
        return row["realized_funding_status"], fund.loc[start, symbol], out

    status, value, report = measure()
    assert status == "complete" and np.isclose(value, .0003)
    assert report["verdict"] == "GO"
    store.append_funding_rates("binance", symbol,
        [rate(start + 8 * hour, .0003)], source="fixture2")
    status, value, report = measure()
    assert status == "conflicting"
    assert pd.isna(value) and report["verdict"] != "GO", (status, value, report["verdict"])
    oos = report["families"]["tsmom"]["out_of_sample"]
    assert oos["funding_pending_bars"] >= 1

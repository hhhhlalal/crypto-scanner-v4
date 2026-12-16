"""Rule portfolio research: timing, funding and cost accounting (offline, synthetic)."""
import numpy as np
import pandas as pd

from learning.research.rule_portfolio import Costs, evaluate_rules, load_panel, rule_weights, simulate
from learning.store import LearningStore

DAY = 86_400_000
T0 = 1735689600000


def _panel(prices):
    index = [T0 + i * DAY for i in range(len(next(iter(prices.values()))))]
    close = pd.DataFrame(prices, index=index, dtype=float)
    return close, pd.DataFrame(0.0, index=index, columns=close.columns)


def test_weights_earn_only_the_next_bar():
    close, funding = _panel({"A": [100, 110, 121, 121], "B": [100, 100, 100, 100]})
    weights = pd.DataFrame({"A": [1.0, 0.0, 0.0, 0.0], "B": 0.0}, index=close.index)
    result = simulate(weights, close, funding, Costs(0, 0))
    # Set at the close of bar 0, held over bar 1 (+10%); nothing after.
    assert np.allclose(result["gross"].to_numpy(), [0.10, 0.0, 0.0])


def test_signal_uses_no_future_prices():
    close, funding = _panel({"A": list(range(100, 130)), "B": list(range(130, 100, -1))})
    base = rule_weights("tsmom", {"lookback": 5}, close, funding)
    changed = close.copy()
    changed.iloc[20:] *= 3.0
    after = rule_weights("tsmom", {"lookback": 5}, changed, funding)
    pd.testing.assert_frame_equal(base.iloc[:20], after.iloc[:20])


def test_costs_and_funding_signs():
    close, funding = _panel({"A": [100, 100, 100], "B": [100, 100, 100]})
    funding.loc[:, "A"] = 0.001  # 0.1% per bar paid by longs
    weights = pd.DataFrame({"A": [0.5, 0.5, 0.5], "B": [-0.5, -0.5, -0.5]}, index=close.index)
    funding.loc[:, "B"] = 0.001
    result = simulate(weights, close, funding, Costs(5, 2))
    # Long A pays 0.05%, short B receives 0.05%: funding nets to zero.
    assert np.allclose(result["funding"], 0.0)
    # Only the first bar trades (gross 1.0 at 7 bps).
    assert np.isclose(result["cost"].iloc[0], 0.0007) and np.isclose(result["cost"].iloc[1], 0.0)


def test_funding_lines_up_with_settlement_bars(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    bars = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0},
                        index=pd.to_datetime([T0 + i * DAY for i in range(4)], unit="ms", utc=True))
    store.append_bars("binance", "A/USDT:USDT", "1d", bars)
    store.append_funding_rates("binance", "A/USDT:USDT", [
        {"funding_time_ms": T0 + 8 * 3_600_000, "funding_rate": 0.001},
        {"funding_time_ms": T0 + DAY, "funding_rate": 0.002},  # at the boundary: belongs to bar 0
        {"funding_time_ms": T0 + DAY + 8 * 3_600_000, "funding_rate": 0.004},
    ])
    close, funding = load_panel(store, "binance", ["A/USDT:USDT"], "1d")
    assert np.isclose(funding["A/USDT:USDT"].iloc[0], 0.003)
    # Bar 1 holds the last archived settlement (0.004); the next one, due 8 h later
    # inside bar 1, is not archived, so bar 1 is unknown, not 0.004 (R1a review, P1-1).
    # tests/test_r1a_review.py shows the value once that settlement is stored.
    assert funding["A/USDT:USDT"].iloc[1:].isna().all()


def test_random_walk_basket_is_not_a_go():
    rng = np.random.default_rng(7)
    prices = {f"C{i}": 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 600))) for i in range(12)}
    close, funding = _panel(prices)
    report = evaluate_rules(close, funding, split_ms=T0 + 360 * DAY, bar_ms=DAY)
    assert report["verdict"] == "NO_GO"
    assert report["families"]["hold"]["verdict"] == "BENCHMARK"

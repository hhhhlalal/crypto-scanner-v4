"""Open-interest / long-short features: parsing, storage and point-in-time joins (offline)."""
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from learning.sources.binance_vision import BinanceVisionCollector, metric_days, parse_metrics
from learning.features.derivatives import (
    DERIVATIVES_FEATURE_NAMES,
    attach_derivatives_features,
    derivatives_feature_order,
    uses_derivatives_features,
)
from learning.store import LearningStore
from tests.test_binance_vision import BASE, FakeArchive, _zip

FIVE_MIN = 300_000
HOUR = 3_600_000
JUN1 = 1748736000000  # 2025-06-01T00:00Z
HEADER = ("create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
          "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio")


@dataclass(frozen=True)
class Cfg:
    enabled: bool = True
    publish_lag_ms: int = FIVE_MIN
    max_staleness_ms: int = 30 * 60_000


def _metrics_rows(start_ms, count, oi=lambda i: 1000.0 + i, ratio=lambda i: 1.5):
    rows = []
    for i in range(count):
        t = start_ms + i * FIVE_MIN
        rows.append({"event_time_ms": t, "open_interest": oi(i), "open_interest_value": oi(i) * 100,
                     "top_trader_account_ratio": 1.2, "top_trader_position_ratio": 2.0,
                     "global_account_ratio": ratio(i), "taker_buy_sell_ratio": 1.0})
    return rows


def test_order_unchanged_when_disabled():
    base = ["a", "b"]
    assert derivatives_feature_order(base, Cfg(enabled=False)) == base
    order = derivatives_feature_order(base, Cfg())
    assert order[:2] == base and tuple(order[2:]) == DERIVATIVES_FEATURE_NAMES
    assert uses_derivatives_features(order) and not uses_derivatives_features(base)


def test_parse_metrics_reads_utc_times_and_sorts():
    rows = [["2025-06-01 00:05:00", "BTCUSDT", "2", "20", "1.1", "1.2", "1.3", "0.9"],
            ["2025-06-01 00:00:00", "BTCUSDT", "1", "10", "1.1", "1.2", "", "0.9"]]
    parsed = parse_metrics(rows)
    assert [row["event_time_ms"] for row in parsed] == [JUN1, JUN1 + FIVE_MIN]
    assert parsed[0]["global_account_ratio"] is None and parsed[1]["open_interest"] == 2.0
    assert metric_days(date(2025, 6, 1), date(2025, 6, 10), date(2025, 6, 3)) == ["2025-06-01", "2025-06-02"]


def test_collector_stores_daily_metrics(tmp_path):
    text = "\n".join([HEADER, "2025-06-01 00:00:00,BTCUSDT,1,10,1.1,1.2,1.3,0.9",
                      "2025-06-01 00:05:00,BTCUSDT,2,20,1.1,1.2,1.3,0.9"])
    fetch = FakeArchive({f"{BASE}/daily/metrics/BTCUSDT/BTCUSDT-metrics-2025-06-01.zip": _zip("m.csv", text)})
    store = LearningStore(str(tmp_path / "db.sqlite"))
    result = BinanceVisionCollector(store, fetch=fetch, workers=2).collect(
        ["BTC/USDT"], [], date(2025, 6, 1), date(2025, 6, 2), funding=False, metrics=True,
        today=date(2025, 6, 3))
    assert result.metrics_inserted == {"BTC/USDT:USDT": 2}
    assert result.files_missing == 1  # 2025-06-02 not in the fake archive
    stored = store.load_derivatives_metrics("binance", "BTC/USDT:USDT")
    assert [row["open_interest"] for row in stored] == [1.0, 2.0]
    # A second run inserts nothing new.
    again = BinanceVisionCollector(store, fetch=fetch).collect(
        ["BTC/USDT"], [], date(2025, 6, 1), date(2025, 6, 1), funding=False, metrics=True,
        today=date(2025, 6, 3))
    assert again.metrics_inserted == {"BTC/USDT:USDT": 0}


def _frame(times):
    return pd.DataFrame({"exchange": "binance", "symbol": "BTC/USDT:USDT", "event_time_ms": times})


def test_features_never_use_unpublished_snapshots(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    # OI grows by 1 per 5 minutes for 30 hours.
    store.append_derivatives_metrics("binance", "BTC/USDT:USDT", _metrics_rows(JUN1, 360))
    signal = JUN1 + 26 * HOUR
    frame, report = attach_derivatives_features(store, _frame([signal]), DERIVATIVES_FEATURE_NAMES, Cfg())
    # Latest usable snapshot is stamped signal - 5 min (published at signal).
    latest_index = (signal - FIVE_MIN - JUN1) // FIVE_MIN
    expected_now = 1000.0 + latest_index
    assert np.isclose(frame["deriv_oi_change_1h"].iloc[0], np.log(expected_now / (expected_now - 12)))
    assert np.isclose(frame["deriv_oi_change_24h"].iloc[0], np.log(expected_now / (expected_now - 288)))
    assert np.isclose(frame["deriv_top_minus_global_log"].iloc[0], np.log(2.0) - np.log(1.5))
    assert np.isclose(frame["deriv_taker_ratio_log_1h"].iloc[0], 0.0)
    assert report["coverage"]["deriv_oi_change_1h"] == 1.0

    # Changing a snapshot that is not yet published at the signal must not change any feature.
    with store._connect() as conn:
        conn.execute("UPDATE derivatives_metrics SET open_interest=1e9, global_account_ratio=99 "
                     "WHERE event_time_ms>=?", (signal,))
    again, _ = attach_derivatives_features(store, _frame([signal]), DERIVATIVES_FEATURE_NAMES, Cfg())
    pd.testing.assert_frame_equal(frame, again)


def test_gaps_become_missing_not_carried_forward(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    store.append_derivatives_metrics("binance", "BTC/USDT:USDT", _metrics_rows(JUN1, 12))
    frame, _ = attach_derivatives_features(store, _frame([JUN1 + 5 * HOUR]), DERIVATIVES_FEATURE_NAMES, Cfg())
    assert frame["deriv_global_ls_log"].isna().all()
    assert frame["deriv_funding_last"].isna().all()


def test_funding_features_use_settled_rates_only(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    rates = [{"funding_time_ms": JUN1 + i * 8 * HOUR, "funding_rate": 0.0001 * (i + 1)} for i in range(4)]
    store.append_funding_rates("binance", "BTC/USDT:USDT", rates)
    times = [JUN1 + 16 * HOUR, JUN1 + 16 * HOUR - 1]
    frame, _ = attach_derivatives_features(store, _frame(times), DERIVATIVES_FEATURE_NAMES, Cfg())
    assert np.isclose(frame["deriv_funding_last"].iloc[0], 0.0003)
    assert np.isclose(frame["deriv_funding_mean_3"].iloc[0], 0.0002)
    assert np.isclose(frame["deriv_funding_last"].iloc[1], 0.0002)  # one ms before settlement
    assert np.isnan(frame["deriv_funding_mean_3"].iloc[1])


def test_trainer_keeps_kronos_cutoff_off_and_blocks_promotion(monkeypatch, tmp_path):
    from learning.trainer import AdaptiveTrainer, _uses_kronos

    trainer = AdaptiveTrainer(LearningStore(str(tmp_path / "db.sqlite")))
    trainer.feature_order = list(trainer.feature_order) + list(DERIVATIVES_FEATURE_NAMES)
    assert not _uses_kronos(trainer.feature_order)
    candidate = {"auc": 0.9, "brier": 0.1, "economic": {"metrics": {"trades": 99, "average_net_return_pct": 1.0}}}
    if trainer.config.mode != "live":
        assert trainer._promotion_decision(candidate, None, True) == (False, "derivatives_features_research_only")

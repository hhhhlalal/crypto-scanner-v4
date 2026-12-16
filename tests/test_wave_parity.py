"""End-to-end SQLite projection -> Entry Policy Lab vs WAVE candle path."""

from types import SimpleNamespace

import pandas as pd
import pytest

from learning.tracking.candle_evaluation import cost_r
from learning.tracking.helpers import _policy_for_trade
from learning.labs.entry_policy import EntryPolicyLab
from learning.evaluation.outcome_analyzer import enrich_plan_outcomes
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_retest_plan

T = 1735689600000
IV = 900000
COST = SimpleNamespace(
    strategy_version="wave-test", fee_bps_per_side=5.0, slippage_bps_per_side=2.0, funding_bps_per_8h=0.0
)


def fixture(store, side="LONG", delay=0, spread=11, wins=True, symbol="TEST/USDT", start=T):
    direction = 1 if side == "LONG" else -1
    policy = {
        "require_retest_confirmation": 1,
        "entry_expiry_bars": 8,
        "confirmation_max_bars": 2,
        "partial_tp_r": 0.8,
        "partial_tp_fraction": 0.5,
        "break_even_trigger_r": 1.0,
        "time_stop_bars": 12,
        "time_stop_min_mfe_r": 0.3,
    }
    data = dict(
        paper_trade_id=symbol + str(start),
        strategy_type="WAVE",
        exchange="binance",
        symbol=symbol,
        timeframe="15m",
        strategy_version=COST.strategy_version,
        policy_version="confirmed-partial-v1",
        signal_time_ms=start,
        signal_decided_at_ms=start + delay,
        fill_eligible_at_ms=start + delay,
        tracking_horizon_bars=12,
        created_at_ms=start + delay,
        updated_at_ms=start + 12 * IV,
        side=side,
        entry_low=99.9,
        entry_high=100.1,
        planned_entry=100.0,
        stop_loss=100.0 - direction,
        take_profit_1=100.0 + direction * 1.4,
        spread_bps_at_signal=spread,
        decision_spread_bps=spread,
        decision_snapshot_version=1,
        exit_policy_version="partial-exit-v1",
        **policy,
    )

    def bar(i, o, hi, lo, c):
        left, right = sorted((100 + direction * lo, 100 + direction * hi))
        return {
            "event_time_ms": start + i * IV,
            "open": 100 + direction * o,
            "low": left,
            "high": right,
            "close": 100 + direction * c,
            "volume": 10.0,
        }

    bars = [bar(0, -0.1, 0.1, -0.2, 0.0)]
    if wins:
        bars.append(bar(1, 0.4, 0.9, 0.3, 0.85))
        bars.extend(bar(i, 0.85, 1.9, 0.75, 1.5) for i in range(2, 12))
    else:
        bars.extend(bar(i, -0.5, -0.4, -1.3, -1.0) for i in range(1, 12))
    frame = pd.DataFrame(bars)
    frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
    store.append_bars("binance", symbol, "15m", frame)
    direct = simulate_retest_plan(data, bars, interval_ms=IV, policy=_policy_for_trade(data))
    data.update(
        status=direct["plan_status"],
        fill_time_ms=direct["fill_time_ms"],
        gross_r=direct["plan_r_multiple"],
        exit_time_ms=direct["outcome_time_ms"],
        partial_time_ms=direct["partial_time_ms"],
        actual_entry_price=direct["actual_entry_price"],
    )
    with store._connect() as conn:
        conn.execute(
            f"INSERT INTO paper_trades ({', '.join(data)}) VALUES ({','.join('?' for _ in data)})",
            tuple(data.values()),
        )
        row = conn.execute(
            "SELECT * FROM paper_trades WHERE paper_trade_id=?", (data["paper_trade_id"],)
        ).fetchone()
    lab = EntryPolicyLab(store, learning_config=COST, lifecycle=_policy_for_trade(row))
    tracker = SimpleNamespace(store=store, cost_model=lab.cost)
    direct.update(cost_r(tracker, row, dict(direct, partial_fraction_used=0.5), bars, IV))
    return lab, direct


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("wins", [True, False])
@pytest.mark.parametrize("delay,spread", [(0, 2), (0, 11), (706000, 11), (960000, 11)])
def test_wave_lab_parity(tmp_path, side, wins, delay, spread):
    store = LearningStore(str(tmp_path / "wave.db"))
    lab, expected = fixture(store, side, delay, spread, wins)
    plans = store.load_paper_trade_plans()
    replay, _ = lab._replay(plans, lab.baseline_policy(), lab._bar_cache(plans))
    row = enrich_plan_outcomes(replay, lab.cost).iloc[0]
    assert row.plan_status == expected["plan_status"]
    if delay:
        assert row.plan_status == "NO_FILL_EXPIRED" and pd.isna(row.fill_time_ms)
    else:
        assert row.fill_time_ms == expected["fill_time_ms"]
        assert row.cost_r == pytest.approx(0.21 if spread == 11 else 0.14)
        assert row.net_r == pytest.approx(expected["net_r"])
        assert bool(row.partial_taken) == wins


def test_mixed_nullable_clock_and_decision_floor(tmp_path):
    store = LearningStore(str(tmp_path / "wave.db"))
    lab, _ = fixture(store, delay=960000)
    fixture(store, symbol="OLD/USDT")
    with store._connect() as conn:
        conn.execute("UPDATE paper_trades SET fill_eligible_at_ms=NULL")
        conn.execute("UPDATE paper_trades SET signal_decided_at_ms=NULL WHERE symbol='OLD/USDT'")
    plans = store.load_paper_trade_plans()
    replay, _ = lab._replay(plans, lab.baseline_policy(), lab._bar_cache(plans))
    assert dict(zip(replay.symbol, replay.plan_status)) == {
        "OLD/USDT": "TP1",
        "TEST/USDT": "NO_FILL_EXPIRED",
    }


def test_partial_weights_only_post_partial_settlements_and_never_double_counts_quotes():
    from learning.backtest import CostModel

    frame = pd.DataFrame(
        [
            {
                "strategy_type": "WAVE",
                "timeframe": "15m",
                "side": "LONG",
                "plan_status": "TP1",
                "plan_r_multiple": 1.1,
                "actual_entry_price": 100.0,
                "stop_loss": 99.0,
                "partial_time_ms": T + IV,
                "fill_time_ms": T,
                "funding_exit_time_ms": T + 4 * IV,
                "outcome_time_ms": T + 3 * IV,
                "funding_before_partial": 0.001,
                "realized_funding_rate_sum_long": 0.003,
                "partial_fraction_used": 0.5,
                "spread_bps_at_signal": 12,
            }
        ]
    )
    cost = CostModel(0.0, 0.0, 0.0)
    assert enrich_plan_outcomes(frame, cost).iloc[0].cost_r == pytest.approx(0.12 + 0.2)
    frame["execution_model"] = "bid-ask-single-entry-v1"
    assert enrich_plan_outcomes(frame, cost).iloc[0].cost_r == pytest.approx(0.3)


def test_observed_net_is_not_reused_by_replay(tmp_path):
    from learning.labs.entry_policy import _metrics, _observed_outcomes

    store = LearningStore(str(tmp_path / "test.db"))
    lab, expected = fixture(store)
    with store._connect() as conn:
        conn.execute("UPDATE paper_trades SET net_r=.123")
    plans = store.load_paper_trade_plans()
    replay, _ = lab._replay(plans, lab.baseline_policy(), lab._bar_cache(plans))
    assert _metrics(_observed_outcomes(plans), lab.cost)["average_net_r"] == pytest.approx(0.123)
    assert _metrics(replay, lab.cost)["average_net_r"] == pytest.approx(expected["net_r"])

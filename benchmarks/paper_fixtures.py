"""Shared synthetic PAPER inputs for offline replay and unit tests."""

from benchmarks.contract_rules import known_rule
from scoring.models import ScoreResult, TradePlan

NOW = 1_900_000_000_000 // 900000 * 900000
RULES = known_rule(contract_size=1, quantity_step=.1, min_quantity=.1, price_tick=.001)


def _plan(entry, stop, tp1, half, side="LONG"):
    sign = 1 if side == "LONG" else -1
    risk = abs(entry - stop)
    return TradePlan(
        side=side, entry=entry, stop_loss=stop, take_profit_1=tp1,
        take_profit_2=entry + sign * 3 * risk, risk_reward_1=abs(tp1 - entry) / risk,
        risk_reward_2=3.0, atr=1.0, entry_low=entry - half, entry_high=entry + half,
        entry_score=80.0, current_price=entry + sign * 1.0, entry_status="WAIT_RETEST",
    )


def _score(plan):
    bull = plan.side == "LONG"
    return ScoreResult(
        symbol="TEST/USDT", trend_score=80 if bull else 20, volume_score=80 if bull else 20,
        derivatives_score=50, sentiment_score=50, total_score=80 if bull else 20,
        ml_probability=None, verdict="STRONG_BULLISH" if bull else "STRONG_BEARISH",
        trade_plan=plan, confluence_ratio=0.9,
        volume_direction="BULLISH" if bull else "BEARISH",
        volume_alignment_ratio=1.0, relative_volume=2.0,
    )

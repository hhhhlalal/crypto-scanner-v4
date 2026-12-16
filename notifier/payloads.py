"""
notifier/payloads.py
=====================
JSON payload serializers and generic WebhookNotifier for external integrations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import aiohttp

from predictor_model import ScoreResult
from scanner.scalp_engine import ScalpSignal
from utils.logger import get_logger

if TYPE_CHECKING:
    from market.news import BreakingNewsAlert
    from scanner.core import ScanCycleResult

log = get_logger("notifier")


class WebhookNotifier:
    """Generic JSON Webhook Notifier."""

    def __init__(self, webhook_url: Optional[str] = None):
        self.webhook_url = webhook_url

    async def send_report(self, cycle: "ScanCycleResult") -> None:
        if not self.webhook_url:
            return
        payload = {
            "scanned": cycle.symbols_scanned,
            "failed": cycle.symbols_failed,
            "duration_seconds": round(cycle.duration_seconds, 2),
            "market_news": {
                "fear_greed_index": cycle.market_news.fear_greed_index,
                "fear_greed_label": cycle.market_news.fear_greed_label,
                "highlights": [
                    {
                        "title": item.title,
                        "source": item.source,
                        "impact": item.impact,
                        "tags": item.tags,
                    }
                    for item in cycle.market_news.highlights
                ],
            },
            "pump_movers": [_mover_to_dict(m) for m in cycle.pump_movers],
            "dump_movers": [_mover_to_dict(m) for m in cycle.dump_movers],
            "trade_setups": [_score_to_dict(s) for s in cycle.trade_setups],
            "top_bullish": [_score_to_dict(s) for s in cycle.top_bullish],
            "top_bearish": [_score_to_dict(s) for s in cycle.top_bearish],
            "scalp_signals": [_scalp_to_dict(s) for s in cycle.scalp_signals],
        }
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.webhook_url, json=payload) as resp:
                    if resp.status >= 300:
                        log.warning(f"Webhook trả về status {resp.status}")
        except Exception as e:  # noqa: BLE001
            log.error(f"Gửi webhook thất bại: {e}")

    async def send_breaking_news(self, alert: "BreakingNewsAlert") -> None:
        if not self.webhook_url:
            return
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.webhook_url, json=_breaking_news_to_dict(alert)) as resp:
                    if resp.status >= 300:
                        log.warning(f"Webhook (breaking news) trả về status {resp.status}")
        except Exception as e:  # noqa: BLE001
            log.error(f"Gửi webhook breaking news thất bại: {e}")


def _breaking_news_to_dict(alert: "BreakingNewsAlert") -> dict:
    d = {
        "type": "breaking_news",
        "symbol": alert.symbol,
        "article_title": alert.article_title,
        "source": alert.source,
        "catalyst_tags": alert.catalyst_tags,
        "catalyst_boost": alert.catalyst_boost,
        "suggested_side": alert.suggested_side,
        "trend_agrees": alert.trend_agrees,
        "is_macro": alert.is_macro,
        "btc_correlation": alert.btc_correlation,
        "detected_at": alert.detected_at,
    }
    if alert.trade_plan:
        tp = alert.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "current_price": tp.current_price,
            "entry_low": tp.entry_low,
            "entry_high": tp.entry_high,
            "entry_basis": tp.entry_basis,
            "entry_status": tp.entry_status,
            "entry_score": tp.entry_score,
            "stop_loss": tp.stop_loss,
            "tp1": tp.take_profit_1,
            "tp2": tp.take_profit_2,
            "sl_basis": tp.sl_basis,
        }
    return d


def _mover_to_dict(mover) -> dict:
    return {
        "symbol": mover.symbol,
        "direction": mover.direction,
        "price_change_pct_24h": mover.price_change_pct_24h,
        "quote_volume_24h": mover.quote_volume_24h,
        "relative_volume": mover.relative_volume,
        "buy_pressure_pct": mover.buy_pressure_pct,
        "volume_delta_ratio": mover.volume_delta_ratio,
        "open_interest_change_pct": mover.open_interest_change_pct,
        "strength_score": mover.strength_score,
    }


def _score_to_dict(s: ScoreResult) -> dict:
    d = {
        "symbol": s.symbol,
        "total_score": round(s.total_score, 2),
        "verdict": s.verdict,
        "confluence_ratio": round(s.confluence_ratio, 3),
        "short_term_score": round(s.short_term_score, 2),
        "medium_term_score": round(s.medium_term_score, 2),
        "wave_signal": s.wave_signal,
        "catalyst_tags": s.catalyst_tags,
        "market_cap": s.market_cap,
        "dilution_ratio": s.dilution_ratio,
        "turnover_ratio": s.turnover_ratio,
        "long_short_ratio": s.long_short_ratio,
        "funding_rate": s.funding_rate,
        "funding_rate_previous": s.funding_rate_previous,
        "funding_rate_mean": s.funding_rate_mean,
        "funding_interval_hours": s.funding_interval_hours,
        "next_funding_time_ms": s.next_funding_time_ms,
        "funding_cap_rate": s.funding_cap_rate,
        "funding_floor_rate": s.funding_floor_rate,
        "mark_price": s.mark_price,
        "index_price": s.index_price,
        "mark_index_basis_pct": s.mark_index_basis_pct,
        "funding_payer": s.funding_payer,
        "funding_regime": s.funding_regime,
        "funding_is_extreme": s.funding_is_extreme,
        "market_risk_flags": s.market_risk_flags,
        "volume_direction": s.volume_direction,
        "volume_alignment_ratio": round(s.volume_alignment_ratio, 3),
        "relative_volume": round(s.relative_volume, 3),
        "volume_delta_ratio": round(s.volume_delta_ratio, 3),
        "buy_pressure_pct": round(s.buy_pressure_pct, 2),
        "taker_buy_pressure_pct": s.taker_buy_pressure_pct,
        "taker_buy_sell_ratio": s.taker_buy_sell_ratio,
        "price_change_pct_24h": s.price_change_pct_24h,
        "quote_volume_24h": s.quote_volume_24h,
        "setup_score": round(s.setup_score, 2),
        "setup_grade": s.setup_grade,
        "actionable": s.actionable,
        "factors": {k: round(v, 2) for k, v in s.factor_breakdown.items()},
    }
    if s.price_projection:
        pp = s.price_projection
        d["price_projection"] = {
            "direction": pp.direction,
            "measured_move_target": pp.measured_move_target,
            "fib_targets": pp.fib_targets,
            "momentum_confidence": pp.momentum_confidence,
        }
    if s.trade_plan:
        tp = s.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "current_price": tp.current_price,
            "entry_low": tp.entry_low,
            "entry_high": tp.entry_high,
            "entry_basis": tp.entry_basis,
            "entry_status": tp.entry_status,
            "entry_score": tp.entry_score,
            "stop_loss": tp.stop_loss,
            "tp1": tp.take_profit_1,
            "tp2": tp.take_profit_2,
            "rr1": tp.risk_reward_1,
            "sl_basis": tp.sl_basis,
            "tp1_basis": tp.tp1_basis,
            "tp2_basis": tp.tp2_basis,
            "rr2": tp.risk_reward_2,
            "liquidity_target": tp.liquidity_target,
            "liquidity_target_notional": tp.liquidity_target_notional,
            "order_book_imbalance": tp.order_book_imbalance,
            "funding_expected_holding_hours": tp.funding_expected_holding_hours,
            "funding_payments": tp.funding_payments,
            "funding_cost_pct": tp.funding_cost_pct,
            "funding_adjusted_rr1": tp.funding_adjusted_rr1,
            "funding_adjusted_rr2": tp.funding_adjusted_rr2,
            "funding_entry_adjustment": tp.funding_entry_adjustment,
        }
    if s.liquidity:
        liq = s.liquidity
        s_liq = {
            "mid_price": liq.mid_price,
            "bid_notional": liq.bid_notional,
            "ask_notional": liq.ask_notional,
            "imbalance": liq.imbalance,
            "bid_clusters": [vars(cluster) for cluster in liq.bid_clusters],
            "ask_clusters": [vars(cluster) for cluster in liq.ask_clusters],
        }
        d["liquidity"] = s_liq
    return d


def _scalp_to_dict(s: ScalpSignal) -> dict:
    d = {
        "symbol": s.symbol,
        "tide": s.tide,
        "side": "LONG" if s.tide == "BULLISH" else "SHORT",
        "rsi": {"1m": s.rsi.rsi_1m, "5m": s.rsi.rsi_5m, "15m": s.rsi.rsi_15m, "1h": s.rsi.rsi_1h},
        "wave_screens_confirmed": s.wave_screens_confirmed,
        "ripple_confirmed": s.ripple_confirmed,
        "note": s.note,
    }
    if s.trade_plan:
        tp = s.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "stop_loss": tp.stop_loss,
            "take_profit": tp.take_profit,
            "risk_reward": tp.risk_reward,
            "basis": tp.basis,
        }
    return d

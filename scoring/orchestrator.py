from typing import Dict, List, Optional
import numpy as np
from config import RISK, WEIGHTS, VOLUME_FLOW, CONSENSUS
from market.capitalization import MarketCapInfo
from market.technical import TAResult
from utils.logger import get_logger
from scoring.models import DerivativesSignal, ScoreResult, TradePlan
from scoring.protocols import MultiFactorScorerProtocol
from scoring.derivatives_scorer import score_derivatives
from scoring.trade_planner import build_smart_trade_plan
from scoring.entry_direction import price_bias
from scoring.setup_finalizer import enrich_trade_plan_with_liquidity, apply_funding_to_trade_plan, finalize_setup_score
from scoring.ml_predictor import MLTrendPredictor, build_ml_features

log = get_logger('orchestrator')

def _clip(val: float) -> float:
    return max(0.0, min(100.0, val))

# =============================================================================
class MultiFactorScorer:
    """Tính Total_Score, verdict, và TradePlan cho một symbol."""

    def __init__(self, ml_predictor: Optional[MLTrendPredictor] = None):
        self.ml = ml_predictor or MLTrendPredictor()

    def score_symbol(
        self,
        symbol: str,
        ta_result: TAResult,
        deriv: DerivativesSignal,
        sentiment_score_0_100: float,
        catalyst_tags: Optional[List[str]] = None,
        market_info: Optional[MarketCapInfo] = None,
        price_change_pct_24h: Optional[float] = None,
        quote_volume_24h: Optional[float] = None,
        current_price: Optional[float] = None,
        extra_features: Optional[Dict[str, Optional[float]]] = None,
    ) -> ScoreResult:
        derivatives_score = score_derivatives(deriv, market_info)

        from learning.regime import classify_regime
        
        # Determine regime from signal-time features
        features = build_ml_features(ta_result)
        snapshot = classify_regime(features)
        if extra_features:
            # Optional model-only features (e.g. Kronos). They feed the ML
            # vector and stored samples, never the rule-based score or regime.
            features.update(extra_features)
        
        w_trend = WEIGHTS.w_trend
        w_vol = WEIGHTS.w_vol
        w_deriv = WEIGHTS.w_deriv
        w_sent = WEIGHTS.w_sent
        
        # LEARN-001: Regime-Adaptive Scoring Weights
        if snapshot.volatility_regime == "HIGH_VOL":
            w_trend = max(0.0, w_trend - 0.10)
            w_vol += 0.10
        if snapshot.trend_regime == "RANGE":
            w_trend = max(0.0, w_trend - 0.10)
            w_deriv += 0.10

        # Normalize to ensure sum is 1.0 (though it should already be, due to balanced +/-)
        total_w = w_trend + w_vol + w_deriv + w_sent
        w_trend /= total_w
        w_vol /= total_w
        w_deriv /= total_w
        w_sent /= total_w

        # ---- Total_Score rule-based (LUÔN tính được, không phụ thuộc ML) ----
        total_score = (
            w_trend * ta_result.trend_score
            + w_vol * ta_result.volume_score
            + w_deriv * derivatives_score
            + w_sent * sentiment_score_0_100
        )
        total_score = _clip(total_score)

        # Vector luôn được tạo và lưu point-in-time, kể cả khi chưa có model.
        # Nhờ đó bot tích lũy dataset cho lần training sau thay vì rơi vào
        # nghịch lý "chưa có model thì không có dữ liệu để train model".

        # ML chỉ là lớp phụ 20%; không được lấn át rule-based volume-first.
        ml_proba: Optional[float] = None
        if self.ml.is_ready:
            # Giữ khả năng đọc model 8-feature cũ mà không bơm số 0 sai
            # phân phối. Model adaptive mới chỉ dùng vector causal ở trên.
            inference_features = dict(features)
            tf1h = ta_result.per_tf.get("1h")
            inference_features.update({
                "derivatives_score": derivatives_score,
                "sentiment_score": sentiment_score_0_100,
                "macd_hist_1h": float(tf1h.macd_hist if tf1h else 0.0),
            })
            ml_proba = self.ml.predict_proba(inference_features)
            if ml_proba is not None:
                ml_score_0_100 = ml_proba * 100.0
                total_score = _clip(0.8 * total_score + 0.2 * ml_score_0_100)

        # ---- Verdict theo NGƯỠNG ĐIỂM + ĐỒNG THUẬN ĐA PHƯƠNG PHÁP ----
        # Total_Score cao/thấp là điều kiện cần. Gate bổ sung kiểm tra tỷ lệ
        # đồng thuận giữa các family (trend, momentum, ADX/DI, breakout).
        # Gate STRONG tạo hạng A; gate QUALIFIED thấp hơn
        # một nấc tạo ứng viên hạng B, nhưng vẫn bắt buộc volume cùng phe và
        # còn phải qua taker/order-book/R:R trước khi được thông báo.
        verdict = "NEUTRAL"
        trade_plan: Optional[TradePlan] = None
        # Indicator/ML luôn dùng nến đã đóng để tránh repaint, nhưng vùng
        # entry phải đo từ ticker hiện tại để scanner 60s phản ứng với giá
        # live thay vì chậm một cây 15m.
        try:
            live_price = float(current_price) if current_price is not None else 0.0
        except (TypeError, ValueError):
            live_price = 0.0
        entry = live_price if np.isfinite(live_price) and live_price > 0 else ta_result.last_close
        atr = ta_result.atr_primary
        strong_confluence = ta_result.confluence_ratio >= CONSENSUS.min_confluence_ratio
        qualified_confluence = (
            ta_result.confluence_ratio >= CONSENSUS.qualified_min_confluence_ratio
        )
        strong_long_volume_ok = (
            ta_result.volume_direction == "BULLISH"
            and ta_result.volume_score >= VOLUME_FLOW.bullish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.min_relative_volume
        )
        strong_short_volume_ok = (
            ta_result.volume_direction == "BEARISH"
            and ta_result.volume_score <= VOLUME_FLOW.bearish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.min_relative_volume
        )
        qualified_long_volume_ok = (
            ta_result.volume_direction == "BULLISH"
            and ta_result.volume_score >= VOLUME_FLOW.qualified_bullish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        )
        qualified_short_volume_ok = (
            ta_result.volume_direction == "BEARISH"
            and ta_result.volume_score <= VOLUME_FLOW.qualified_bearish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        )
        strong_long_trend_ok = ta_result.trend_score >= 55.0
        strong_short_trend_ok = ta_result.trend_score <= 45.0
        qualified_long_trend_ok = ta_result.trend_score >= RISK.qualified_bullish_trend
        qualified_short_trend_ok = ta_result.trend_score <= RISK.qualified_bearish_trend
        can_build_plan = entry > 0 and atr > 0

        if total_score >= RISK.qualified_bullish_threshold:
            if (
                total_score >= RISK.strong_bullish_threshold
                and strong_confluence
                and strong_long_volume_ok
                and strong_long_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("LONG", entry, atr, ta_result.per_tf)
                verdict = "STRONG_BULLISH" if trade_plan else "WEAK_BULLISH"
            elif (
                qualified_confluence
                and qualified_long_volume_ok
                and qualified_long_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("LONG", entry, atr, ta_result.per_tf)
                verdict = "QUALIFIED_BULLISH" if trade_plan else "WEAK_BULLISH"
            else:
                verdict = "WEAK_BULLISH"
        elif total_score <= RISK.qualified_bearish_threshold:
            if (
                total_score <= RISK.strong_bearish_threshold
                and strong_confluence
                and strong_short_volume_ok
                and strong_short_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("SHORT", entry, atr, ta_result.per_tf)
                verdict = "STRONG_BEARISH" if trade_plan else "WEAK_BEARISH"
            elif (
                qualified_confluence
                and qualified_short_volume_ok
                and qualified_short_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("SHORT", entry, atr, ta_result.per_tf)
                verdict = "QUALIFIED_BEARISH" if trade_plan else "WEAK_BEARISH"
            else:
                verdict = "WEAK_BEARISH"

        # Record the first failed qualified predicate using the values already
        # computed. Never rescore, reorder, or require the stronger Grade A gate.
        wave_gate = "below_direction_thresholds"
        if verdict != "NEUTRAL":
            long_side = verdict.endswith("BULLISH")
            side = "LONG" if long_side else "SHORT"
            checks = (
                ("confluence", qualified_confluence),
                ("volume_direction", ta_result.volume_direction == ("BULLISH" if long_side else "BEARISH")),
                ("volume", qualified_long_volume_ok if long_side else qualified_short_volume_ok),
                ("trend", qualified_long_trend_ok if long_side else qualified_short_trend_ok),
                ("price_or_atr", can_build_plan),
            )
            reason = "plan" if trade_plan else next((name for name, ok in checks if not ok), "geometry")
            wave_gate = side + "." + reason

        # Paired attribution on the same symbol. Freeze regime, ML and volume,
        # do not create plans or request additional books for this experiment.
        from scoring.wave_direction import shadow_gate
        shadow = shadow_gate(
            ta_result, total_score, w_trend, w_deriv,
            score_derivatives(deriv, market_info, symmetric=True) - derivatives_score,
            ml_proba is not None, qualified_long_volume_ok, qualified_short_volume_ok, can_build_plan)
        return ScoreResult(
            shadow_wave_gate=shadow,
            entry_price_bias=price_bias(ta_result) if trade_plan else None,
            symbol=symbol,
            wave_gate=wave_gate,
            trend_score=ta_result.trend_score,
            volume_score=ta_result.volume_score,
            derivatives_score=derivatives_score,
            sentiment_score=sentiment_score_0_100,
            total_score=total_score,
            ml_probability=ml_proba,
            verdict=verdict,
            trade_plan=trade_plan,
            confluence_ratio=ta_result.confluence_ratio,
            short_term_score=ta_result.short_term_score,
            medium_term_score=ta_result.medium_term_score,
            wave_signal=ta_result.wave_signal,
            price_projection=(ta_result.per_tf.get("1h").price_projection if ta_result.per_tf.get("1h") else None),
            catalyst_tags=catalyst_tags or [],
            long_short_ratio=deriv.long_short_ratio,
            funding_rate=deriv.funding_rate,
            funding_rate_previous=deriv.funding_rate_previous,
            funding_rate_mean=deriv.funding_rate_mean,
            funding_interval_hours=deriv.funding_interval_hours,
            next_funding_time_ms=deriv.next_funding_time_ms,
            funding_cap_rate=deriv.funding_cap_rate,
            funding_floor_rate=deriv.funding_floor_rate,
            mark_price=deriv.mark_price,
            index_price=deriv.index_price,
            mark_index_basis_pct=deriv.mark_index_basis_pct,
            open_interest_change_pct=deriv.open_interest_change_pct,
            market_cap=market_info.market_cap if market_info else None,
            dilution_ratio=market_info.dilution_ratio if market_info else None,
            turnover_ratio=market_info.turnover_ratio if market_info else None,
            market_risk_flags=market_info.risk_flags if market_info else [],
            volume_direction=ta_result.volume_direction,
            volume_alignment_ratio=ta_result.volume_alignment_ratio,
            relative_volume=ta_result.relative_volume,
            volume_delta_ratio=ta_result.volume_delta_ratio,
            buy_pressure_pct=ta_result.buy_pressure_pct,
            price_change_pct_24h=price_change_pct_24h,
            quote_volume_24h=quote_volume_24h,
            ml_features=features,
            factor_breakdown={
                "trend": ta_result.trend_score,
                "volume": ta_result.volume_score,
                "derivatives": derivatives_score,
                "sentiment": sentiment_score_0_100,
            },
        )

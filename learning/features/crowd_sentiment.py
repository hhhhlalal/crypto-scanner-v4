"""Crowd Sentiment & Normalized EMA Feature Module (Shadow Mode).

This module computes quantitative hypotheses regarding market participants and
price-volume dynamics without claiming certainty of intent.

It strictly operates in SHADOW MODE:
- Computes, records, and displays data without altering active trade signals,
  trade verdicts, or capital sizing.
- Point-in-time compliant.
- Clearly separates:
    A. Trend Strength (Normalized EMA slope, fast/slow relation, (price - EMA)/ATR).
    B. Crowding (Funding extremity, OI change vs price move, taker imbalance).
    C. Exhaustion & Absorption Risk (High volume low progress, over-extension > 3 ATR).
    D. Data Quality & Completeness (Missing fields, snapshot age).
"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class CrowdSentimentHypothesis:
    """Structured hypothesis generated from market crowd telemetry."""

    symbol: str
    event_time_ms: int
    rule_version: str = "crowd-v1.0"
    
    # Primary classification hypothesis
    market_regime_hypothesis: str = "NEUTRAL_UNCERTAIN"
    evidence_strength: float = 0.5  # 0.0 to 1.0 (Not calibrated win probability)
    
    # 4 Decoupled dimensions
    trend_strength: Dict[str, Any] = field(default_factory=dict)
    crowding: Dict[str, Any] = field(default_factory=dict)
    exhaustion_risk: Dict[str, Any] = field(default_factory=dict)
    data_quality: Dict[str, Any] = field(default_factory=dict)
    
    # Explainability factors
    supporting_factors: List[str] = field(default_factory=list)
    opposing_factors: List[str] = field(default_factory=list)
    
    # Shadow mode flag
    is_shadow_mode: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CrowdSentimentAnalyzer:
    """Quantitative analyzer for crowd positioning and EMA structure."""

    VERSION = "crowd-v1.1"

    @staticmethod
    def evaluate(
        *,
        symbol: str,
        price: float,
        atr: float,
        ema20: float,
        ema50: float,
        ema200: float,
        timeframe: str = "15m",
        as_of_ms: Optional[int] = None,
        # Multi-timeframe trend context (e.g. 1h, 4h)
        higher_tf_ema_alignment: Optional[int] = None,  # +1 bullish, -1 bearish, 0 neutral
        # Derivatives & Flow telemetry
        funding_rate: Optional[float] = None,
        open_interest: Optional[float] = None,
        open_interest_change_24h_pct: Optional[float] = None,
        taker_buy_sell_ratio: Optional[float] = None,
        long_short_ratio: Optional[float] = None,
        relative_volume: Optional[float] = None,
        candle_body: Optional[float] = None,
        order_book_imbalance: Optional[float] = None,
        snapshot_time_ms: Optional[int] = None,
        price_change_24h_pct: Optional[float] = None,
    ) -> CrowdSentimentHypothesis:
        """Evaluates crowd positioning and EMA behavior point-in-time."""
        now_ms = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
        supporting: List[str] = []
        opposing: List[str] = []
        
        # --- Dimension D: Data Quality & Completeness ---
        missing_fields: List[str] = []
        if funding_rate is None or not math.isfinite(funding_rate):
            missing_fields.append("funding_rate")
        if open_interest is None or not math.isfinite(open_interest):
            missing_fields.append("open_interest")
        if open_interest_change_24h_pct is None or not math.isfinite(open_interest_change_24h_pct):
            missing_fields.append("oi_change")
        if taker_buy_sell_ratio is None or not math.isfinite(taker_buy_sell_ratio):
            missing_fields.append("taker_flow")
        if relative_volume is None or not math.isfinite(relative_volume):
            missing_fields.append("relative_volume")
            
        data_freshness_seconds = (
            (now_ms - snapshot_time_ms) / 1000.0
            if snapshot_time_ms is not None
            else None
        )
        total_fields = 5
        available_fields = total_fields - len(missing_fields)
        completeness_ratio = available_fields / float(total_fields)
        
        data_quality = {
            "completeness_ratio": round(completeness_ratio, 2),
            "missing_fields": missing_fields,
            "data_freshness_seconds": round(data_freshness_seconds, 1) if data_freshness_seconds is not None else None,
            "is_stale": data_freshness_seconds is None or not 0 <= data_freshness_seconds <= 300,
            "timestamp_status": "missing" if data_freshness_seconds is None else ("future" if data_freshness_seconds < 0 else "observed"),
        }

        # --- Dimension A: Trend Strength & EMA Architecture ---
        safe_atr = max(1e-8, float(atr)) if math.isfinite(atr) and atr > 0 else max(1e-8, price * 0.01)
        ema_ribbon_bullish = ema20 > ema50 > ema200
        ema_ribbon_bearish = ema20 < ema50 < ema200
        
        # Distance from EMA20 in ATR units
        distance_ema20_atr = (price - ema20) / safe_atr
        distance_ema50_atr = (price - ema50) / safe_atr
        
        # Slope/Spread between EMA20 and EMA50 normalized by ATR
        ema_spread_atr = (ema20 - ema50) / safe_atr
        
        trend_direction = "BULLISH" if ema20 > ema50 else ("BEARISH" if ema20 < ema50 else "NEUTRAL")
        trend_alignment_score = 0
        if ema_ribbon_bullish:
            trend_alignment_score += 2
        elif ema_ribbon_bearish:
            trend_alignment_score -= 2
        elif price > ema200:
            trend_alignment_score += 1
        elif price < ema200:
            trend_alignment_score -= 1
            
        if higher_tf_ema_alignment == 1:
            trend_alignment_score += 1
        elif higher_tf_ema_alignment == -1:
            trend_alignment_score -= 1

        trend_strength = {
            "trend_direction": trend_direction,
            "ema_ribbon_aligned": ema_ribbon_bullish or ema_ribbon_bearish,
            "distance_from_ema20_atr": round(distance_ema20_atr, 2),
            "distance_from_ema50_atr": round(distance_ema50_atr, 2),
            "ema20_50_spread_atr": round(ema_spread_atr, 2),
            "alignment_score": trend_alignment_score,
            "near_ema20_retest": abs(distance_ema20_atr) <= 0.8,
        }

        # --- Dimension B: Crowding & Positioning ---
        # Extreme funding rates indicate crowded directional positioning
        # Standard in CCXT: 0.0001 = 0.01% (8h). >= 0.0003 is elevated, >= 0.0005 is extreme.
        funding = float(funding_rate) if funding_rate is not None and math.isfinite(funding_rate) else 0.0
        oi_change = (
            float(open_interest_change_24h_pct)
            if open_interest_change_24h_pct is not None and math.isfinite(open_interest_change_24h_pct)
            else 0.0
        )
        taker_ratio = (
            float(taker_buy_sell_ratio)
            if taker_buy_sell_ratio is not None and math.isfinite(taker_buy_sell_ratio)
            else 1.0
        )
        
        is_crowded_long = funding >= 0.0005 or (funding >= 0.0002 and taker_ratio >= 1.5)
        is_crowded_short = funding <= -0.0005 or (funding <= -0.0002 and taker_ratio <= 0.67)
        
        crowding_state = "UNKNOWN" if "funding_rate" in missing_fields else "NEUTRAL"
        if is_crowded_long:
            crowding_state = "CROWDED_LONG"
        elif is_crowded_short:
            crowding_state = "CROWDED_SHORT"

        crowding = {
            "crowding_state": crowding_state,
            "funding_rate_pct": None if "funding_rate" in missing_fields else round(funding * 100.0, 4),
            "open_interest_change_24h_pct": None if "oi_change" in missing_fields else round(oi_change, 2),
            "taker_buy_sell_ratio": None if "taker_flow" in missing_fields else round(taker_ratio, 3),
            "long_short_ratio": round(float(long_short_ratio), 3) if long_short_ratio else None,
            "is_elevated_funding": abs(funding) >= 0.0003,
        }

        # --- Dimension C: Exhaustion & Absorption Risk ---
        # 1. Price over-extended from mean: > 3 ATR from EMA20
        overextended = abs(distance_ema20_atr) >= 2.5
        
        # 2. Absorption: High volume but little price progression (body < 0.5 ATR while RVOL > 1.8)
        rvol = float(relative_volume) if relative_volume is not None and math.isfinite(relative_volume) else 1.0
        body = float(candle_body) if candle_body is not None and math.isfinite(candle_body) else safe_atr
        absorption_suspected = (rvol >= 1.8) and (body <= 0.45 * safe_atr)
        
        # 3. Short covering vs aggressive buying:
        # Price rising strongly while OI drops sharply indicates short covering fuel, not aggressive new capital.
        # Compare price and OI over the SAME horizon; being above an EMA does
        # not establish a price rise during the OI measurement window.
        matched_price = price_change_24h_pct is not None and math.isfinite(price_change_24h_pct)
        short_covering_suspected = bool(matched_price and price_change_24h_pct > 0 and oi_change <= -4.0)
        long_unwinding_suspected = bool(matched_price and price_change_24h_pct < 0 and oi_change <= -4.0)

        exhaustion_level = "LOW"
        if overextended and abs(funding) >= 0.0004:
            exhaustion_level = "HIGH"
        elif overextended or absorption_suspected:
            exhaustion_level = "MEDIUM"

        exhaustion_risk = {
            "exhaustion_level": exhaustion_level,
            "is_overextended_from_ema": overextended,
            "absorption_suspected": absorption_suspected,
            "short_covering_suspected": short_covering_suspected,
            "long_unwinding_suspected": long_unwinding_suspected,
        }

        # --- Synthesis of Hypotheses ---
        # Classify the combined state without false dogmatism:
        evidence = 0.5
        if ema_ribbon_bullish and abs(distance_ema20_atr) <= 1.2 and not is_crowded_long and taker_ratio >= 1.05:
            hypothesis = "TREND_SUPPORTED_BULLISH"
            supporting.append("Bullish EMA ribbon alignment with healthy retest range")
            supporting.append(f"Taker buy ratio healthy ({taker_ratio:.2f})")
            if funding < 0.0002:
                supporting.append("Funding rate not overheated")
            evidence = 0.75
        elif ema_ribbon_bearish and abs(distance_ema20_atr) <= 1.2 and not is_crowded_short and taker_ratio <= 0.95:
            hypothesis = "TREND_SUPPORTED_BEARISH"
            supporting.append("Bearish EMA ribbon alignment with healthy retest range")
            supporting.append(f"Taker sell pressure healthy (ratio {taker_ratio:.2f})")
            evidence = 0.75
        elif overextended and is_crowded_long:
            hypothesis = "CROWDED_CHASE_LONG"
            opposing.append(f"Price extended {distance_ema20_atr:.1f} ATR from EMA20")
            opposing.append(f"Funding rate elevated ({funding*100:.3f}%) indicating late longs")
            evidence = 0.70
        elif overextended and is_crowded_short:
            hypothesis = "CROWDED_CHASE_SHORT"
            opposing.append(f"Price extended {abs(distance_ema20_atr):.1f} ATR below EMA20")
            opposing.append(f"Negative funding ({funding*100:.3f}%) indicating late shorts")
            evidence = 0.70
        elif short_covering_suspected:
            hypothesis = "SHORT_COVERING_RALLY"
            supporting.append("Price rising over the matched 24h OI window")
            opposing.append(f"Open interest contracting ({oi_change:.1f}%) suggests short squeeze rather than fresh accumulation")
            evidence = 0.65
        elif long_unwinding_suspected:
            hypothesis = "LONG_UNWINDING_FLUSH"
            supporting.append("Price falling over the matched 24h OI window")
            opposing.append(f"Open interest contracting ({oi_change:.1f}%) suggests long liquidation cascade")
            evidence = 0.65
        elif absorption_suspected:
            hypothesis = "ABSORPTION_CONSOLIDATION"
            supporting.append(f"High relative volume ({rvol:.1f}x)")
            opposing.append("Small candle body indicates liquidity absorbing flow; trend continuation pending confirmation")
            evidence = 0.60
        else:
            hypothesis = "NEUTRAL_UNCERTAIN"
            evidence = 0.50

        if completeness_ratio < 0.6:
            evidence = min(evidence, 0.50)
            opposing.append(f"Incomplete market telemetry: missing {', '.join(missing_fields)}")

        if data_quality["is_stale"]:
            hypothesis = "DATA_UNAVAILABLE"
            evidence = 0.0
            opposing.append("Snapshot timestamp missing, stale or in the future")

        return CrowdSentimentHypothesis(
            symbol=symbol,
            event_time_ms=now_ms,
            rule_version=CrowdSentimentAnalyzer.VERSION,
            market_regime_hypothesis=hypothesis,
            evidence_strength=round(evidence, 2),
            trend_strength=trend_strength,
            crowding=crowding,
            exhaustion_risk=exhaustion_risk,
            data_quality=data_quality,
            supporting_factors=supporting,
            opposing_factors=opposing,
            is_shadow_mode=True,
        )

"""Observe the scanner's pre-ranking RSI decision without registering a trade."""
from dataclasses import asdict

from config import SCALP
from learning.capture.market_producers import _regime, _safe_json, digest
from scanner.scalp_engine import evaluate_scalp_signal, newest_candle_closes, prepare_scalp

VERSION = "scalp-rsi-observation-v1"


def observe_scalp(symbol, ta, frames, cutoff, decision_ms):
    """Keep rejected observations and distinguish exchange, feature and receipt clocks."""
    closes = newest_candle_closes(frames)
    feature = getattr(ta, "as_of_ms", None)
    identity = digest(["binance", symbol, VERSION, decision_ms])
    row = dict(symbol=symbol, exchange="binance", method="scalp_rsi", producer_version=VERSION,
               signal_time_ms=decision_ms, opportunity_id=identity, candidate_id=digest([identity, "scalp_rsi"]),
               candle_close_ms=closes, data_as_of_ms=cutoff, feature_available_at_ms=feature,
               plan=None, confirmed=False, status="missing_frames", regime={}, regime_version=None)
    if not all(key in closes for key in ("1m", "5m", SCALP.tide_timeframe)) or not feature:
        return row
    if feature > cutoff or cutoff > decision_ms or max(closes.values()) > cutoff:
        return dict(row, status="missing_causal_clock")
    signal = evaluate_scalp_signal(symbol, ta, frames)
    plan = signal.trade_plan if signal else None
    regime, features = _regime(ta, decision_ms, plan.side if plan else None)
    row.update(regime=regime, regime_version=regime["regime_version"], features=features)
    if signal is None:
        return _safe_json(dict(row, status="rejected_tide_or_wave"))
    row.update(tide=signal.tide, confluence_factors=signal.confluence_factors,
               wave_screens_confirmed=signal.wave_screens_confirmed, rsi=asdict(signal.rsi))
    if not signal.ripple_confirmed or plan is None:
        return _safe_json(dict(row, status="rejected_ripple_or_plan"))
    prepare_scalp(signal, frames.get("5m"), None, cutoff)
    evidence = getattr(signal, "entry_evidence", None)
    if evidence:
        row["entry_evidence"] = evidence
        if evidence.get("feasible") is False:
            return _safe_json(dict(row, status="rejected_rr"))
    return _safe_json(dict(row, plan=asdict(plan), confirmed=True, status="accepted"))

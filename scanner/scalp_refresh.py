"""A bounded recheck for long HYBRID scans. Keep WAVE's earlier inputs frozen."""
from __future__ import annotations

import asyncio
from collections import Counter
from copy import copy

from config import DATA_QUALITY, SCALP
from learning.tracking.signal_clock import capital_clock
from market.technical import compute_timeframe_signal
from scanner.scalp_engine import evaluate_scalp_signal, newest_candle_closes, prepare_scalp, scalp_priority
from utils.logger import get_logger

log = get_logger("scalp_refresh")


async def refresh_shortlist(collector, signals, ta_map, universe):
    """Refetch at most the selected symbols once, never relabel an old bar as fresh."""
    candidates = [s for s in signals if getattr(s, "entry_evidence", None)
                  and getattr(s, "data_as_of_ms", None) and getattr(s, "ripple_confirmed", False)]
    if not candidates:
        return signals, ta_map, universe, {}
    cutoff = int(await collector.get_server_time_ms())
    grace = int(DATA_QUALITY.candle_close_grace_ms)
    latest = cutoff - grace
    # Avoid paying for an extra pass on fast cycles. At most one refresh,
    # and the capital clock still runs independently at actual registration.
    def needs_refresh(s):
        closes = s.candle_close_ms
        _, reason = capital_clock(closes.get("1m"), closes.get("5m"), cutoff, s.data_as_of_ms)
        return (cutoff - s.data_as_of_ms >= 60_000 or cutoff - closes.get("1m", 0) >= 120_000
                or reason is not None)

    stale = [s for s in candidates if needs_refresh(s)]
    if not stale:
        return signals, ta_map, universe, {}
    ta, bundles = dict(ta_map), dict(universe)
    counts = Counter(requested=len(stale))
    refreshed = {id(s) for s in stale}
    keep = [s for s in signals if id(s) not in refreshed]

    async def refresh(old):
        symbol = old.symbol
        try:
            result = copy(ta_map[symbol])
            bundle = copy(universe[symbol])
            hour = result.per_tf.get("1h")
            hour_close = int(getattr(hour, "event_time_ms", 0)) + 3_600_000
            frames = list(SCALP.fine_timeframes)
            if hour_close != latest // 3_600_000 * 3_600_000:
                frames.append("1h")
            fine = await collector.fetch_fine_timeframes(symbol, frames, as_of_ms=cutoff)
            closes = newest_candle_closes(fine)
            for frame in frames:
                step = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}[frame]
                if closes.get(frame) != latest // step * step:
                    counts["missing_closed_bar"] += 1
                    return
            if "1h" in frames:
                hour = compute_timeframe_signal("1h", fine["1h"])
                if hour is None:
                    counts["missing_tide"] += 1
                    return
                result.per_tf = {**result.per_tf, "1h": hour}
            # Dedupe against the latest actual 15m close, never the wall clock.
            result.as_of_ms = closes["15m"]
            bundle.ohlcv = {**bundle.ohlcv, **fine}
            signal = evaluate_scalp_signal(symbol, result, {k: bundle.ohlcv[k] for k in (*frames, "1h")})
            if not signal or not signal.ripple_confirmed or signal.tide != old.tide:
                counts["lost_confirmation"] += 1
                return
            signal.data_as_of_ms = cutoff
            prepare_scalp(signal, fine["5m"], bundle, cutoff)
            ta[symbol], bundles[symbol] = result, bundle
            counts["reconfirmed"] += 1
            return signal
        except Exception as error:
            counts["refresh_error"] += 1
            log.warning("SCALP refresh {} failed ({})", symbol, type(error).__name__)

    results = await asyncio.gather(*(refresh(s) for s in stale))
    keep.extend(s for s in results if s is not None)
    keep.sort(key=scalp_priority, reverse=True)
    return keep, ta, bundles, dict(counts)

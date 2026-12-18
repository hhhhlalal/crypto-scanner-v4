"""Offline SCALP admission study with Binance UM monthly archives. Never writes a trading DB.

Run from the project root with python -m scripts.compare_scalp_entries DIRECTORY --months ...
Each YYYY-MM needs SYMBOL-1m-YYYY-MM.zip and SYMBOL-fundingRate-YYYY-MM.zip
with matching .CHECKSUM files from data.binance.vision/data/futures/um/monthly.
Minute opens are a quote proxy, not historical bid/ask or evidence of fills.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from config import LEARNING, SCALP, TRADE_LIFECYCLE
from learning.execution import rr_guard
from market.technical import compute_timeframe_signal
from scanner.scalp_engine import _compute_rsi, determine_tide, evaluate_scalp_signal, prepare_scalp

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT")
MINUTE = 60_000
AGG = dict(open="first", high="max", low="min", close="last", volume="sum")


def read(path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != Path(str(path) + ".CHECKSUM").read_text().split()[0]:
        raise ValueError(f"Bad archive hash: {path.name}")
    return pd.read_csv(path, compression="zip")


def load(directory, symbol, months):
    def series(kind):
        return pd.concat(read(directory / f"{symbol}-{kind}-{month}.zip") for month in months)
    bars = series("1m").set_index("open_time")[list(AGG)]
    if not np.all(np.diff(bars.index) == MINUTE) or bars.index[0] % (60 * MINUTE):
        raise ValueError("Missing, duplicated or misaligned minute")
    bars.index = pd.to_datetime(bars.index, unit="ms", utc=True)
    funding = series("fundingRate")
    # Exchange timestamps can differ by a few ms. Check every expected settlement.
    times = funding.calc_time.to_numpy(dtype=np.int64)
    intervals = funding.funding_interval_hours.to_numpy() * 60 * MINUTE
    rates = funding.last_funding_rate.to_numpy()
    if (len(times) < 2 or not np.isfinite(rates).all()
            or not np.all(np.abs(np.diff(times) - intervals[1:]) < MINUTE)
            or times[0] > bars.index[0].timestamp()*1000 + MINUTE
            or times[-1]+intervals[-1] < bars.index[-1].timestamp()*1000):
        raise ValueError(f"Incomplete funding for {symbol}")
    return bars, (times, rates)


def opportunities(symbol, bars):
    """Five-minute scan. All window endpoints are exclusive, including the hourly tide."""
    frames = {1: bars, **{n: bars.resample(f"{n}min").agg(AGG) for n in (5, 15, 60)}}
    # Prefilter the expensive higher-timeframe pass with causal RSI. Recheck
    # every accepted observation in evaluate_scalp_signal on the actual windows.
    rsi = {n: _compute_rsi(df.close, SCALP.rsi_fast_period if n == 1 else SCALP.rsi_period).to_numpy()
           for n, df in frames.items() if n < 60}
    cached_hour = None
    for i in range(240*60, len(bars)-301, 5):
        fast = rsi[1][i-6:i]
        wave = (rsi[5][i//5-1], rsi[15][i//15-1])
        long = min(fast) <= SCALP.rsi2_extreme_low and min(wave) <= SCALP.oversold_threshold
        short = max(fast) >= SCALP.rsi2_extreme_high and max(wave) >= SCALP.overbought_threshold
        if not (long or short):
            continue
        hour = i // 60
        if hour != cached_hour:
            tide = compute_timeframe_signal("1h", frames[60].iloc[hour-240:hour])
            if tide is None:
                raise ValueError("No tide indicators")
            ta = SimpleNamespace(per_tf={"1h": tide})
            direction = determine_tide(ta)
            cached_hour = hour
        if not ((long and direction == "BULLISH") or (short and direction == "BEARISH")):
            continue
        closed = {f"{n}m": frames[n].iloc[i//n-240:i//n] for n in (1, 5, 15)}
        sig = evaluate_scalp_signal(symbol, ta, closed, quality=True, reclaim=True)
        if sig and sig.ripple_confirmed and sig.trade_plan:
            yield i, sig, closed["5m"]


def outcome(prices, stamps, funding, i, plan, zone, costs, *, guarded):
    """One-minute delayed sampled opens. Never use overlapping bars or synthetic high/low fills."""
    d = 1 if plan.side == "LONG" else -1
    # The paper intent clock is the most recent 15m close, expiry 12 x 5m.
    for j in range(i+1, i//15*15 + 60):
        entry = prices[j] * (1 + d * 0.0001)
        exit_quote = prices[j] * (1 - d * 0.0001)
        if guarded and (d*(exit_quote-plan.stop_loss) <= 0 or d*(exit_quote-plan.take_profit) >= 0):
            return j, None, "stop_before_fill" if d*(exit_quote-plan.stop_loss) <= 0 else "target_before_fill"
        if zone[0] <= entry <= zone[1]:
            break
    else:
        return i//15*15 + 60, None, "expired"
    risk = abs(entry-plan.stop_loss)
    mfe = 0.
    for k in range(j+1, j+241):
        exit_price = prices[k] * (1 - d * 0.0001)
        move = d * (exit_price-entry)
        mfe = max(mfe, move/risk)
        if (d*(exit_price-plan.stop_loss) <= 0 or d*(exit_price-plan.take_profit) >= 0
                or (k-j >= 120 and mfe < 0.2)):
            break
    times, rates = funding
    a,b = times.searchsorted([stamps[j], stamps[k]], side="right")
    funding_paid = d * entry * rates[a:b].sum()
    fee = (costs.fee_bps_per_side + costs.slippage_bps_per_side) / 10_000
    reason = ("stop" if d*(exit_price-plan.stop_loss) <= 0 else
              "target" if d*(exit_price-plan.take_profit) >= 0 else "timed_exit")
    return k, (move - fee*(entry+exit_price) - funding_paid) / risk, reason


def study(directory, months, symbols, costs, policy):
    k = rr_guard.cost_fraction(fee_bps_per_side=costs.fee_bps_per_side,
                               slippage_bps_per_side=costs.slippage_bps_per_side)
    totals = {name: Counter() for name in ("alpha34", "alpha35", "reclaim_trial")}
    for symbol in symbols:
        bars, funding = load(directory, symbol, months)
        prices = bars.open.to_numpy()
        stamps = (bars.index.asi8 // 1_000_000 if bars.index.unit == "ns" else
                  bars.index.as_unit("ms").asi8)
        busy = Counter()
        for i, sig, closed in opportunities(symbol, bars):
            for name, stats in totals.items():
                if name != "reclaim_trial" and sig.entry_evidence["reclaim"]:
                    continue
                stats["signals"] += 1
                s = deepcopy(sig)
                p = s.trade_plan
                if name == "alpha34":
                    p.stop_loss, p.take_profit, p.entry_low, p.entry_high = (
                        round(v, 6) for v in (p.stop_loss, p.take_profit, p.entry_low, p.entry_high))
                    zone = rr_guard.clip_zone(p.side, p.entry_low, p.entry_high, p.stop_loss, p.take_profit,
                                              k, policy.min_net_risk_reward)
                else:
                    s.entry_evidence["allow_reclaim"] = name == "reclaim_trial"
                    prepare_scalp(s, closed, None, int(stamps[i]), costs=costs, policy=policy)
                    zone = (p.entry_low, p.entry_high) if s.entry_evidence["feasible"] else None
                if zone is None:
                    continue
                stats["feasible"] += 1
                if busy[name] >= i:
                    continue
                stats["admitted"] += 1
                stats["direction_correct_15m"] += int((prices[i+16]-prices[i+1]) *
                                                     (1 if p.side == "LONG" else -1) > 0)
                end, net, reason = outcome(prices, stamps, funding, i, p, zone, costs,
                                            guarded=name != "alpha34")
                stats[reason] += 1
                busy[name] = end
                if net is None:
                    continue
                stats["fills"] += 1
                stats[p.side] += 1
                stats["net_r"] += net
                if net > 0:
                    stats["wins"] += 1
                    stats["positive_r"] += net
                elif net < 0:
                    stats["losses"] += 1
                    stats["negative_r"] -= net
    for row in totals.values():
        row["direction_accuracy_15m"] = row["direction_correct_15m"]/row["admitted"] if row["admitted"] else None
        row["payoff"] = ((row["positive_r"]/row["wins"])/(row["negative_r"]/row["losses"])
                         if row["wins"] and row["losses"] else None)
        row["net_r_per_signal"] = row["net_r"]/row["signals"] if row["signals"] else None
    return {"months": months, "symbols": symbols, "minimum": policy.min_net_risk_reward,
            "fee_bps": costs.fee_bps_per_side, "slippage_bps": costs.slippage_bps_per_side,
            "execution": "minute_open_proxy_2bps_spread_no_capital", "arms": totals}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--months", nargs="+", required=True)
    parser.add_argument("--symbols", nargs="+", default=SYMBOLS)
    args = parser.parse_args()
    policy = replace(TRADE_LIFECYCLE, min_net_risk_reward=1.2, partial_tp_r=0., partial_tp_fraction=1.)
    print(json.dumps(study(args.directory, args.months, args.symbols, LEARNING, policy),
                     indent=2, allow_nan=False))

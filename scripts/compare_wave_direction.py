"""Independent WAVE indicator check on fixed six-hour samples. No trade simulation."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from market.technical import compute_timeframe_signal
from scoring.entry_direction import price_bias
from scripts.compare_scalp_entries import AGG, SYMBOLS, load


def evaluate(bars):
    frames = {n: bars.resample(f"{n}min").agg(AGG) for n in (15, 60)}
    prices = bars.open.to_numpy()
    counts = Counter(sample=0, agreed=0, correct=0, hour_correct=0, ties=0, disagreed=0)
    for i in range(240*60, len(bars)-61, 6*60):
        # Both windows end strictly before the first possible execution quote.
        ta = SimpleNamespace(as_of_ms=int(bars.index[i].timestamp()*1000), per_tf={
            name: compute_timeframe_signal(name, frames[n].iloc[i//n-240:i//n])
            for n, name in ((15, "15m"), (60, "1h"))})
        bias = price_bias(ta)
        counts["sample"] += 1
        if not bias:
            continue
        original = ta.per_tf["1h"].trend_sub_score - 50
        move = prices[i+61] - prices[i+1]
        counts["agreed"] += 1
        counts["long" if bias > 0 else "short"] += 1
        counts["correct"] += int(bias * move > 0)
        counts["hour_correct"] += int(original * move > 0)
        counts["disagreed"] += int(bias * original <= 0)
        counts["ties"] += int(move == 0)
    return counts


def study(directory, months, symbols):
    results = {}
    totals = Counter()
    for symbol in symbols:
        bars, _ = load(directory, symbol, months)
        results[symbol] = evaluate(bars)
        totals.update(results[symbol])
    n = totals["agreed"]
    return {"months": months, "step_hours": 6, "horizon_minutes": 60, "symbols": results,
            "totals": dict(totals), "accuracy": totals["correct"]/n if n else None,
            "hour_accuracy_same_samples": totals["hour_correct"]/n if n else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--months", nargs="+", required=True)
    parser.add_argument("--symbols", nargs="+", default=SYMBOLS)
    args = parser.parse_args()
    print(json.dumps(study(args.directory, args.months, args.symbols), indent=2, allow_nan=False))

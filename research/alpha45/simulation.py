"""Alpha.45C synthetic fixtures. No market, account, registry or promotion interface."""

import argparse
import json
import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

START = datetime(2031, 1, 1, tzinfo=timezone.utc)
BARS_PER_DAY = 96
HOLD = 4
CAPITAL = 100_000  # integer milli-USDT
EXTRA = {"A": 0, "C": 3, "B": 1}
MIN_GRADE = {"A": 0, "B": 1, "C": 2}
STRESS_LAG = 2  # first executable tick + one extra
EXIT_BUFFER = HOLD + STRESS_LAG
RISK_BPS = 450
PATTERNS = ("normal", "quiet", "sparse", "rare", "clustered", "regime", "flat")


@dataclass(frozen=True)
class Signal:
    symbol: int
    side: int  # +1 long, -1 short
    grade: int  # exogenous synthetic flag known at decision


@dataclass(frozen=True)
class Bar:
    slot: int  # consecutive 15-minute ticks from START
    mid: int  # one shared synthetic price index, in milli-USDT per lot
    depth: int  # available quote notional, in milli-USDT
    funding_bps: int = 0  # applied to positions carried into this tick
    signal: Signal | None = None


def market(seed: int, days: int, pattern: str) -> tuple[Bar, ...]:
    """Draw the tape once. Replay never draws random numbers or edits the tape."""
    if (
        type(seed) is not int
        or not 0 <= seed < 2**32
        or type(days) is not int
        or not 1 <= days <= 366
    ):
        raise ValueError("Expected an unsigned 32-bit seed and 1–366 synthetic days")
    if pattern not in PATTERNS:
        raise ValueError("Unknown synthetic pattern")
    rng = random.Random(seed)
    mid, move = 5_000, 0
    tape = []
    for day in range(days):
        active = pattern != "quiet" and (pattern != "sparse" or rng.random() < 0.20)
        for i in range(BARS_PER_DAY):
            slot = day * BARS_PER_DAY + i
            if pattern in ("rare", "clustered"):
                if not slot or pattern == "rare" or rng.random() >= 0.60:
                    move = -285 if rng.random() < 0.05 else 15
            elif pattern == "regime":
                move = (
                    rng.randint(-12, 24) if day < days // 2 else rng.randint(-125, 113)
                )
            else:
                move = 0 if pattern == "flat" else rng.randint(-65, 65)
            mid = min(10_000, max(2_500, mid + move))
            signal = None
            if active and rng.random() < 0.15:
                signal = Signal(rng.randrange(6), rng.choice((-1, 1)), rng.randrange(3))
            funding = rng.choice((-2, 1, 3)) if slot % 32 == 0 else 0
            depth = rng.choice((800_000, 2_000_000, 5_000_000))
            tape.append(Bar(slot, mid, depth, funding, signal))
    return tuple(tape)


def _validate(tape):
    if not 0 < len(tape) <= 366 * BARS_PER_DAY or len(tape) % BARS_PER_DAY:
        raise ValueError("Expected complete synthetic days")
    for i, bar in enumerate(tape):
        if (
            not isinstance(bar, Bar)
            or any(
                type(v) is not int
                for v in (bar.slot, bar.mid, bar.depth, bar.funding_bps)
            )
            or bar.slot != i
            or not 2_500 <= bar.mid <= 10_000
            or bar.depth <= 0
        ):
            raise ValueError("Missing, unordered or invalid synthetic quote")
        sig = bar.signal
        if sig is not None and (
            not isinstance(sig, Signal)
            or any(type(v) is not int for v in (sig.side, sig.symbol, sig.grade))
            or sig.side not in (-1, 1)
            or sig.symbol not in range(6)
            or sig.grade not in range(3)
        ):
            raise ValueError("Invalid synthetic signal")


def _ceil(n, d):
    return (n + d - 1) // d


def _bps(value, rate):
    return _ceil(value * rate, 10_000)


@dataclass
class _Position:
    decision: int
    opened: int
    signal: Signal
    entry_mid: int
    entry: int
    lots: int
    margin: int
    risk: int
    funding: int = 0


def _cash(p, mid, fee_bps, slip_bps):
    # Charge adverse slippage via signed cash against the clean mid-to-mid move.
    side = p.signal.side
    exit_price = mid - side * _bps(mid, slip_bps)
    gross = side * (mid - p.entry_mid) * p.lots
    slip = -(abs(p.entry - p.entry_mid) + abs(exit_price - mid)) * p.lots
    fees = -(_bps(p.entry * p.lots, fee_bps) + _bps(exit_price * p.lots, fee_bps))
    return {
        "gross_milli": gross,
        "signed_fees_milli": fees,
        "signed_slip_milli": slip,
        "signed_funding_milli": p.funding,
        "net_before_opex_milli": gross + slip + fees + p.funding,
    }


def _size(signal, entry, depth, capital, positions):
    if any(p.signal.symbol == signal.symbol for p in positions):
        return 0, "occupied_symbol"
    if any(p.signal.symbol // 2 == signal.symbol // 2 for p in positions):
        return 0, "correlation"
    margin, risk = _ceil(entry, 10), _bps(entry, RISK_BPS)
    # Rounded down to whole lots. Synthetic portfolio caps exercise competition.
    limits = {
        "depth": depth // 100 // entry,
        "per_trade_margin": (capital * 22 // 1000) // margin,
        "per_trade_risk": (capital // 100) // risk,
        "portfolio_margin": (capital * 33 // 1000 - sum(p.margin for p in positions))
        // margin,
        "portfolio_risk": (capital * 15 // 1000 - sum(p.risk for p in positions))
        // risk,
    }
    binding = min(limits, key=limits.get)
    return max(0, limits[binding]), binding


def _book(tape, book, stress, calendar):
    fee, slip, lag = (6, 4, STRESS_LAG) if stress else (5, 2, 1)
    records, settlements, positions = [], [], []
    balance = CAPITAL
    for bar in tape:
        slot = bar.slot
        if slot % BARS_PER_DAY == 0:
            day = calendar[slot // BARS_PER_DAY]
            balance -= day["common_milli"] + day[f"{book}_extra_milli"]

        # Settle before testing a new fill. Open gains cannot fund another trade.
        capital = balance
        for p in tuple(positions):
            side = p.signal.side
            charge = _bps(bar.mid * p.lots, abs(bar.funding_bps))
            p.funding += side * (-charge if bar.funding_bps > 0 else charge)
            move = (bar.mid - p.entry_mid) * side * 100
            cash = _cash(p, bar.mid, fee, slip)
            net = cash["net_before_opex_milli"]
            if slot - p.opened < HOLD and -4 * p.entry_mid < move < 8 * p.entry_mid:
                capital += min(0, net)
                continue
            stamp = (START + timedelta(minutes=15 * slot)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            settlements.append(
                dict(
                    event=f"{book}-e{p.decision}",
                    position=f"{book}-p{p.decision}",
                    opportunity=f"o{p.decision}",
                    book=book,
                    occurred_utc=stamp,
                    known_utc=stamp,
                    kind="SETTLE",
                    **cash,
                )
            )
            positions.remove(p)
            balance += net
            capital += net

        decision = slot - lag
        if decision < 0 or tape[decision].signal is None:
            continue
        sig = tape[decision].signal
        if decision + EXIT_BUFFER >= len(tape):
            continue  # common admission window, including stressed liquidation time
        entry = bar.mid + sig.side * _bps(bar.mid, slip)
        depth = bar.depth // 2 if stress else bar.depth
        if sig.grade < MIN_GRADE[book]:
            lots, reason = 0, "filtered"
        else:
            lots, reason = _size(sig, entry, depth, capital, positions)
        records.append(
            {
                "book": book,
                "opportunity": f"o{decision}",
                "decision": decision,
                "assessed": slot,
                "mid": bar.mid,
                "entry": entry if lots else None,
                "depth": depth,
                "lots": lots,
                "reason": reason,
                "open_before": [p.decision for p in positions],
                "capital_milli": capital,
            }
        )
        if lots:
            positions.append(
                _Position(
                    decision,
                    slot,
                    sig,
                    bar.mid,
                    entry,
                    lots,
                    _ceil(entry, 10) * lots,
                    _bps(entry, RISK_BPS) * lots,
                )
            )
    if positions:
        raise ValueError("Unsettled synthetic positions")
    return balance, records, settlements


def replay(tape: tuple[Bar, ...]) -> dict:
    """Return paired traces, daily cost calendar and signed settlement components."""
    _validate(tape)
    days = len(tape) // BARS_PER_DAY
    calendar = [
        dict(
            date_utc=(START + timedelta(days=d)).date().isoformat(),
            evidence="complete",
            common_milli=10,
            **{f"{book}_extra_milli": cost for book, cost in EXTRA.items()},
        )
        for d in range(days)
    ]
    out = {}
    for scenario in ("base", "stress"):
        balances, records, settlements = {}, [], []
        for book in EXTRA:
            balances[book], trace, events = _book(
                tape, book, scenario == "stress", calendar
            )
            records.extend(trace)
            settlements.extend(events)
        out[scenario] = {
            "allocations": records,
            "settlements": settlements,
            "balances_milli": balances,
        }
    return {
        "mode": "synthetic_execution_only",
        "use_for_inference": False,
        "outside_admission": [f"o{b.slot}" for b in tape[-EXIT_BUFFER:] if b.signal],
        "calendar": calendar,
        "scenarios": out,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seed", type=int, required=True)
    cli.add_argument("--days", type=int, required=True)
    cli.add_argument("--pattern", choices=PATTERNS, required=True)
    args = cli.parse_args()
    if not 1 <= args.days <= 366:
        cli.error("Expected 1–366 synthetic days")
    report = replay(market(args.seed, args.days, args.pattern))
    summary = {}
    for name, data in report["scenarios"].items():
        counts = Counter(row["book"] for row in data["settlements"])
        summary[name] = {
            "settled": {k: counts[k] for k in EXTRA},
            "rejected": dict(
                Counter(r["reason"] for r in data["allocations"] if not r["lots"])
            ),
        }
    print(
        json.dumps(
            dict(
                **vars(args),
                mode=report["mode"],
                use_for_inference=False,
                outside_admission=len(report["outside_admission"]),
                scenarios=summary,
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

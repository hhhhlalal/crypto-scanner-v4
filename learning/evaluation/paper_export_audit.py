"""Offline audit of anonymized WAVE CSV exports. No scanner, exchange or DB access."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from learning.tracking.helpers import OPEN_STATUSES, RESOLVED_EXIT_STATUSES
from learning.tracking.trade_lifecycle import confirmation_close_ms, simulate_position

NO_TRADE = {
    "CANCELLED_RR",
    "NO_FILL_EXPIRED",
    "NO_CONFIRMATION_EXPIRED",
    "NO_EXEC_FILL",
}
ANCHOR = "N_nogate"
COSTS = ("cost_near_sl_edge", "cost_far_edge", "cost_centre")
CONTRASTS = (
    "B-A",
    "C1_cancel-A",
    "C2_wait_new_centre-A",
    "C3_wait_old_centre-A",
    "D_partial_at_fill-A",
    "E_rr_adaptive_v1-A",
    "B-C1_cancel",
    "A-N_nogate",
)


def simulate_confirmed_close(
    bars,
    *,
    fill_index,
    interval_ms,
    side,
    stop,
    target,
    policy,
    first_touch_time_ms=None,
    observation_complete=True,
):
    """Research path for a confirmed close. Keep next-open and quote fills separate."""
    if not 0 <= fill_index < len(bars) or interval_ms <= 0:
        raise ValueError("Invalid confirmation candle")
    candle = bars[fill_index]
    close_ms = confirmation_close_ms(candle, interval_ms)
    return simulate_position(
        bars,
        side=side,
        stop=stop,
        target=target,
        actual_entry=float(candle["close"]),
        fill_index=fill_index,
        fill_time_ms=close_ms,
        confirmation_time_ms=close_ms,
        first_touch_time_ms=first_touch_time_ms,
        policy=policy,
        observation_complete=observation_complete,
    )


def _indexed(rows):
    if rows.xid.isna().any() or not rows.xid.is_unique:
        raise ValueError("Missing or duplicate opportunity ID")
    return rows.set_index("xid")


def _interval(delta, times, hours):
    """Descriptive UTC block bootstrap, ratio of sums, fixed seed for reproducibility."""
    blocks = delta.groupby(times // (hours * 3_600_000)).agg(["sum", "count"])
    if len(blocks) < 3:
        return None
    rng = np.random.default_rng(11)
    totals, counts = blocks["sum"].to_numpy(), blocks["count"].to_numpy()
    means = []
    for _ in range(50):
        draw = rng.integers(0, len(blocks), (100, len(blocks)))
        means.extend(totals[draw].sum(axis=1) / counts[draw].sum(axis=1))
    return np.percentile(means, [5, 95]).tolist()


def paired_contrast(rows, left, right):
    """One clock and cost source. Only known no-trades and gate refusals contribute zero."""
    if any(
        k in rows and rows[k].nunique(dropna=False) != 1 for k in ("clock", "cost_src")
    ):
        raise ValueError("Mixed cohorts")
    anchor = _indexed(rows[rows.branch == ANCHOR])
    if (
        anchor.empty
        or not anchor.gate_ok.isin([True, False]).all()
        or not np.isfinite(anchor.signal_ms).all()
    ):
        raise ValueError("Incomplete reference cohort")
    passed = anchor.gate_ok.eq(True)

    def utility(name):
        arm = _indexed(rows[rows.branch == name])
        expected = anchor.index if name == ANCHOR else anchor.index[passed]
        if (
            not arm.index.isin(expected).all()
            or not arm.signal_ms.eq(anchor.signal_ms.reindex(arm.index)).all()
        ):
            raise ValueError(f"Inconsistent cohort for {name}")
        if not arm.gate_ok.eq(anchor.gate_ok.reindex(arm.index)).all():
            raise ValueError(f"Conflicting gate for {name}")
        valid = (
            arm.filled.eq(True)
            & arm.status.isin(RESOLVED_EXIT_STATUSES)
            & np.isfinite(arm.net_r)
        )
        refused = arm.filled.eq(False) & arm.status.isin(NO_TRADE) & arm.net_r.isna()
        value = arm.net_r.where(valid).mask(refused, 0.0).reindex(anchor.index)
        return value if name == ANCHOR else value.mask(~passed, 0.0)

    delta = utility(left) - utility(right)
    unknown = delta.isna()
    result = {
        "n_parent": len(anchor),
        "n_gate": int(passed.sum()),
        "n": int(delta.count()),
        "unresolved_ids": delta.index[unknown].tolist(),
        "r_per_opportunity": None,
        "r_per_passing": None,
        "sum_r": None,
        "ci90_6h": None,
        "ci90_day": None,
    }
    if not unknown.any():
        result.update(
            r_per_opportunity=float(delta.mean()),
            sum_r=float(delta.sum()),
            r_per_passing=float(delta[passed].mean()) if passed.any() else None,
            ci90_6h=_interval(delta, anchor.signal_ms, 6),
            ci90_day=_interval(delta, anchor.signal_ms, 24),
        )
    return result


def registration_counts(rows):
    rows = _indexed(rows)
    if not rows.in_trade_decision.isin([0, 1]).all():
        raise ValueError("Missing registration decision")
    registered = rows[rows.in_trade_decision == 1]
    if not registered.in_opp_registered.isin([0, 1]).all():
        raise ValueError("Missing initial registration flag")
    first = int(registered.in_opp_registered.sum())
    return {
        "registered": len(registered),
        "first": first,
        "later": len(registered) - first,
    }


def settlement_report(tracker, ledger):
    """Reconcile tracker exits and account settlements independently, by trade ID."""
    d, h = _indexed(tracker), _indexed(ledger)
    if set(d.index) != set(h.index):
        raise ValueError("Tracker and ledger IDs differ")
    d = d.reindex(h.index)
    closed = (
        d.status.isin(RESOLVED_EXIT_STATUSES)
        & np.isfinite(h.net_r)
        & np.isfinite(h.exit_ms)
        & h.exit_ms.eq(d.exit_time_ms)
        & h.exit_ms.ge(h.signal_ms)
    )
    if "net_r" in d:
        closed &= np.isclose(d.net_r, h.net_r, rtol=0, atol=1e-9)
    opened = d.status.isin(OPEN_STATUSES) & h.exit_ms.isna() & d.exit_time_ms.isna()
    if h.period.isna().any() or not h.funded.isin([True, False]).all():
        raise ValueError("Unknown period or account status")
    periods = {}
    for period, group in h.groupby("period"):
        done = group[closed.loc[group.index]]
        funded = done.loc[done.funded.eq(True), "net_pnl_usdt"]
        active = int(opened.loc[group.index].sum())
        periods[period] = {
            "filled": len(group),
            "closed": len(done),
            "open": active,
            "unresolved": len(group) - len(done) - active,
            "net_r": float(done.net_r.sum()) if len(done) else None,
            "funded_closed": int(np.isfinite(funded).sum()),
            "net_pnl_usdt": float(funded.sum())
            if len(funded) and np.isfinite(funded).all()
            else None,
        }
    eligible = h[closed & h.has_exante.eq(True)]
    k2 = {"closed_exante": len(eligible)}
    for threshold in (0.15, 0.20, 0.25):
        by_cost = {}
        for cost in COSTS:
            known = np.isfinite(eligible[cost])
            kept = eligible[known & (eligible[cost] <= threshold)]
            by_cost[cost] = {
                "kept": len(kept),
                "missing": int((~known).sum()),
                "net_r": float(kept.net_r.sum()) if len(kept) else None,
            }
        k2[f"at_{threshold:.2f}".replace(".", "_")] = by_cost
    return {
        "periods": periods,
        "k2": k2,
        "unresolved_ids": h.index[~(closed | opened)].tolist(),
    }


def clock_differences(rows, interval_ms):
    """Flag old research timestamps relative to A. Never rewrite an archived trade."""
    a = _indexed(rows[rows.branch.eq("A") & rows.filled.eq(True)])
    checks = {}
    for name in ("C2_wait_new_centre", "D_partial_at_fill", "selftest_A_via_wait_path"):
        arm = _indexed(rows[rows.branch.eq(name) & rows.filled.eq(True)])
        common = a.index.intersection(arm.index)
        gaps = a.loc[common, "fill_ms"] - arm.loc[common, "fill_ms"]
        checks[name] = {
            "paired": len(common),
            "early_one_bar": int(gaps.eq(interval_ms).sum()),
            "differences_ms": {
                key: int(gap) if np.isfinite(gap) else None
                for key, gap in gaps.items()
                if gap != 0
            },
        }
    return checks


def audit(directory: Path):
    hashes = {}

    def read(prefix):
        paths = list(directory.glob(prefix + "_*.csv"))
        if len(paths) != 1:
            raise ValueError(f"Expected one {prefix} export")
        path = paths[0]
        with path.open("rb") as handle:
            digest = hashlib.sha256()
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
            hashes[path.name] = digest.hexdigest()
            handle.seek(0)
            return pd.read_csv(handle, low_memory=False, dtype={"xid": str})

    parents, rows = _indexed(read("B1")), read("E1")
    contrasts, clocks = [], {}
    usable = rows[rows.branch.ne("skip")]
    if usable[["clock", "cost_src", "branch"]].isna().any().any():
        raise ValueError("Missing branch, cost source or clock")
    if not (parents.in_624 == (parents.in_726 & parents.in_629)).all():
        raise ValueError("Inconsistent bar and cost coverage")
    for (cost, clock), group in usable.groupby(["cost_src", "clock"]):
        if cost not in {"exante", "recon", "round1"}:
            raise ValueError("Unknown cost source")
        expected = parents.index[parents.in_624 if cost == "exante" else parents.in_726]
        if set(group.loc[group.branch.eq(ANCHOR), "xid"]) != set(expected):
            raise ValueError(f"Parent IDs differ for {cost}/{clock}")
        for contrast in CONTRASTS:
            record = paired_contrast(group, *contrast.split("-"))
            contrasts.append(dict(cost=cost, clock=clock, contrast=contrast, **record))
        clocks[f"{cost}/{clock}"] = clock_differences(group, 900_000)
    if not contrasts:
        raise ValueError("Empty export")
    return dict(
        version="paper-export-audit-v1",
        scope="wave_15m_offline_only",
        registrations=registration_counts(read("C1")),
        **settlement_report(read("D1"), read("H1")),
        contrasts=contrasts,
        clock_diagnostics=clocks,
        input_sha256=hashes,
    )


def reference_summary(report):
    """Small dataset fingerprint without per-trade rows, for repeatable comparison."""
    key = "exante/C2_verified_decision"
    primary = [
        row
        for row in report["contrasts"]
        if f"{row['cost']}/{row['clock']}" == key and row["contrast"] == "B-A"
    ]
    if len(primary) != 1 or primary[0]["unresolved_ids"] or report["unresolved_ids"]:
        raise ValueError("Missing or unresolved reference data")
    wave = report["periods"]["A36"]
    return {
        "input_sha256": report["input_sha256"],
        "contrasts": len(report["contrasts"]),
        "incomplete_contrasts": sum(
            bool(row["unresolved_ids"]) for row in report["contrasts"]
        ),
        "registered_window": report["registrations"],
        "n_parent": primary[0]["n_parent"],
        "n_gate": primary[0]["n_gate"],
        "delta_r_per_opportunity": round(primary[0]["r_per_opportunity"], 8),
        "closed_exante": report["k2"]["closed_exante"],
        "wave": {
            k: round(v, 6) if isinstance(v, float) else v for k, v in wave.items()
        },
        "legacy_clock": {
            name: [row["paired"], row["early_one_bar"]]
            for name, row in report["clock_diagnostics"][key].items()
        },
    }


if __name__ == "__main__":
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="Directory of anonymized B1/C1/D1/E1/H1 CSV files"
    )
    parser.add_argument(
        "--reference", type=Path, help="Compare against the frozen Alpha.36 summary"
    )
    args = parser.parse_args()
    report = audit(args.directory)
    if args.reference:
        expected = json.loads(args.reference.read_text(encoding="utf-8"))
        summary = reference_summary(report)
        if summary != expected:
            mismatches = sorted(
                k
                for k in summary.keys() | expected.keys()
                if summary.get(k) != expected.get(k)
            )
            parser.error("Reference mismatch: " + ", ".join(mismatches))
        report["reference_verified"] = True
    print(json.dumps(report, indent=2, allow_nan=False))

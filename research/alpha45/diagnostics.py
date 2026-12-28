"""Offline, known-truth counterexamples for Alpha.45. No registry or market data."""

import argparse
import json
import math
from collections import Counter, defaultdict
from fractions import Fraction

import numpy as np

# Previously examined single-statistic examples. Never fit a threshold here.
_CUTOFF = {84: Fraction(2987, 1000), 175: Fraction(3375, 1000)}
# Toy paired worlds, in USDT/day after operating costs: E[C], E[C-A], E[C-B].
_WORLDS = {
    "absolute_null": (0.0, 0.015, 0.010),
    "A_margin_null": (0.020, 0.005, 0.010),
    "B_margin_null": (0.020, 0.015, 0.0),
    "alternative": (0.020, 0.015, 0.010),
    "stress_A_null": (0.020, 0.015, 0.010),
    "all_null": (0.0, 0.005, 0.0),
}
_BATCH = 512


def count_ceiling(days):
    """Exact ceiling in the toy paired model. Stress days are a subset of base."""
    if type(days) is not int or days not in _CUTOFF:
        raise ValueError("Expected 84 or 175 synthetic days")
    minimum = max(30, math.ceil(200 / 3))
    weight = sum(
        math.comb(days, k) * 3**k * 2 ** (days - k) for k in range(minimum, days + 1)
    )
    return Fraction(weight, 5**days)


def _week(previous, copy_pct):
    # Integer weights, denominator 100**7. Day one is stationary, including
    # for the dependent chain with transition probabilities 2% and 62%.
    paths = {(previous, 0): 1}
    for _ in range(7):
        step = defaultdict(int)
        for (last, losses), mass in paths.items():
            p = 5 if last is None or not copy_pct else (62 if last else 2)
            step[0, losses] += mass * (100 - p)
            step[1, losses + 1] += mass * p
        paths = step
    return paths


def rare_tail(days, copy_pct):
    """Exact unconditional rejection and flat-block probabilities for +1/-19."""
    if type(days) is not int or days not in _CUTOFF:
        raise ValueError("Expected 84 or 175 synthetic days")
    if type(copy_pct) is not int or copy_pct not in (0, 60):
        raise ValueError("Expected copy percentage 0 or 60")
    weeks = {last: _week(last, copy_pct) for last in (None, 0, 1)}
    states = {(None, 0, 0): 1}
    blocks = days // 7
    for b in range(1, blocks + 1):
        step = defaultdict(int)
        for (last, k, q), mass in states.items():
            for (end, losses), weight in weeks[last].items():
                total, squares = k + losses, q + losses**2
                # A non-flat prefix stays non-flat. Keep a nonpositive final
                # mean only while it can still contribute to the flat count.
                if 20 * total < days or b * squares == total**2:
                    step[end, total, squares] += mass * weight
        states = step
    rejected = flat = 0
    for (_, k, q), mass in states.items():
        variation = blocks * q - k**2
        if variation == 0:
            flat += mass
        elif (
            days > 20 * k
            and (days - 20 * k) ** 2 * (blocks - 1)
            > (20 * _CUTOFF[days]) ** 2 * variation
        ):
            rejected += mass
    return Fraction(rejected, 100**days), Fraction(flat, 100**days)


def _test(x, cutoff):
    """One row per simulated path. A zero standard error is inconclusive."""
    blocks = x.reshape(len(x), -1, 7).mean(axis=2)
    se = blocks.std(axis=1, ddof=1) / math.sqrt(blocks.shape[1])
    flat = se <= 1e-12
    return (~flat) & (blocks.mean(axis=1) > cutoff * se), flat


def _nulls(rng, shape):
    # Each model has zero expected calendar-day mean.
    u = rng.random(shape)
    yield "sparse", np.where(u < 0.01, -19, np.where(u < 0.20, 1, 0))
    loss = rng.random(shape) < 0.05
    copy = rng.random(shape) < 0.60
    for day in range(1, shape[1]):
        loss[:, day] = np.where(copy[:, day], loss[:, day - 1], loss[:, day])
    yield "copy60_win_noise", np.where(loss, -19, rng.normal(1, 0.02, shape))
    k = 2 * shape[1] // 3
    x = rng.normal(0.15, 0.2, shape)
    x[:, k:] = rng.normal(-0.15 * k / (shape[1] - k), 2, x[:, k:].shape)
    yield "regime", x


def _means(world, scenario):
    if world == "stress_A_null" and scenario == "stress":
        return _WORLDS["A_margin_null"]
    return _WORLDS[world]


def _paired(rng, shape, cutoff):
    # Shared draws across all worlds, books and scenarios. Trading differences
    # only occur on action days. Daily operating costs accrue even when idle.
    u, v = rng.random((2, *shape))
    z1, z2, z3 = 2 * rng.integers(0, 2, (3, *shape)) - 1
    for world in _WORLDS:
        joint = np.ones(shape[0], dtype=bool)
        eligible = joint.copy()
        inconclusive = ~joint
        events = {}
        for scenario, f, trades in (("base", 0.8, 4), ("stress", 0.6, 3)):
            m, a, b = _means(world, scenario)
            active = u < f
            action = active & (v < 0.20 / f)
            settled_days = active.sum(axis=1)
            eligible &= (settled_days >= 30) & (settled_days * trades >= 200)
            control = active * ((m - a + 0.010) / f + 0.080 * z1) - 0.010
            ca = action * ((a + 0.003) / 0.20 + 0.060 * z2) - 0.003
            cb = action * ((b + 0.002) / 0.20 + 0.040 * z3) - 0.002
            for name, series in (
                ("absolute", control + ca),
                ("vs_A", ca - 0.005),
                ("vs_B", cb),
            ):
                rejected, flat = _test(series, cutoff)
                events[f"{scenario}_{name}"] = rejected
                joint &= rejected
                inconclusive |= flat
        events.update(
            joint_statistics=joint,
            joint_with_counts=joint & eligible,
            insufficient_counts=~eligible,
            any_inconclusive=inconclusive,
        )
        yield world, events


def _simulate(days, seed, paths):
    cutoff = float(_CUTOFF[days])
    null_rng, paired_rng = (
        np.random.Generator(np.random.PCG64([seed, days, stream])) for stream in (1, 2)
    )
    counts = defaultdict(Counter)
    for offset in range(0, paths, _BATCH):
        shape = (min(paths - offset, _BATCH), days)
        for model, x in _nulls(null_rng, shape):
            rejected, flat = _test(x, cutoff)
            counts[model].update(
                reject=int(rejected.sum()), inconclusive=int(flat.sum())
            )
        for world, events in _paired(paired_rng, shape, cutoff):
            counts[world].update({k: int(v.sum()) for k, v in events.items()})
    return counts


def diagnostic_report(*, calibration_seed=450701, verification_seed=450702, paths=2048):
    """Two independent development runs at fixed historical cutoffs, no selection."""
    seeds = {"calibration": calibration_seed, "verification": verification_seed}
    if (
        any(type(s) is not int or not 0 <= s < 2**32 for s in seeds.values())
        or calibration_seed == verification_seed
    ):
        raise ValueError("Use two distinct unsigned 32-bit integer seeds")
    if type(paths) is not int or not 1 <= paths <= 100_000:
        raise ValueError("Expected 1 to 100000 paths per cell")
    exact = []
    cells = []
    for days, cutoff in _CUTOFF.items():
        tail = {}
        for pct in (0, 60):
            rejected, flat = rare_tail(days, pct)
            tail[str(pct)] = {"reject": float(rejected), "inconclusive": float(flat)}
        exact.append(
            {
                "days": days,
                "cutoff": float(cutoff),
                "by_copy_pct": tail,
                "count_only_ceiling": float(count_ceiling(days)),
            }
        )
        for phase, seed in seeds.items():
            for model, counts in _simulate(days, seed, paths).items():
                cells.append(
                    {
                        "phase": phase,
                        "days": days,
                        "model": model,
                        "counts": dict(counts),
                    }
                )

    # Two-sided Hoeffding bound plus a union bound over all reported Monte
    # Carlo proportions. No independence across columns or worlds is assumed.
    family = sum(len(row["counts"]) for row in cells)
    radius = math.sqrt(math.log(2 * family / 0.05) / (2 * paths))
    return {
        "status": "synthetic_diagnostic_only",
        "g3_authorized": False,
        "auto_promote": False,
        "missing_checks": ["execution_replay", "drawdown", "cvar95", "reconciliation"],
        "paired_expectations_usdt_per_day": {
            name: {
                scenario: dict(
                    zip(("C", "C_minus_A", "C_minus_B"), _means(name, scenario))
                )
                for scenario in ("base", "stress")
            }
            for name in _WORLDS
        },
        "paired_margins_usdt_per_day": {"C": 0, "C_minus_A": 0.005, "C_minus_B": 0},
        "exact": exact,
        "seeds": seeds,
        "paths_per_cell": paths,
        "batch_size": _BATCH,
        "generator": "PCG64",
        "numpy_version": np.__version__,
        "mc_family_size": family,
        "illustrative_precision": {
            "target_radius": 0.01,
            "paths_required_per_cell": math.ceil(
                math.log(2 * family / 0.05) / (2 * 0.01**2)
            ),
            "enough_paths": radius <= 0.01,
        },
        "simultaneous_radius_95": min(1.0, radius),
        "cells": cells,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paths", type=int, default=2048)
    args = parser.parse_args()
    if not 1 <= args.paths <= 100_000:
        parser.error("--paths must be between 1 and 100000")
    print(json.dumps(diagnostic_report(paths=args.paths), indent=2, allow_nan=False))

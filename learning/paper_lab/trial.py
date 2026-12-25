"""One prospective PAPER review, never a model switch or execution instruction."""

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path

import numpy as np

from config import (
    LEARNING,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    POLICY_GOVERNANCE,
    TRADE_LIFECYCLE,
)
from learning.capture.aa_identity import identity
from learning.wave.health import settings_id

from . import registry
from .books import PAIRS, STRESS, tracker_for
from .journal import DAY

SEED = 371940
BLOCK = 7
DRAWS = 4096
# Four absolute tests, four paired comparisons and a second benchmark for K9.
ALPHA = 0.05 / 9


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def configuration():
    policy = TRADE_LIFECYCLE
    book = PAPER_PORTFOLIO
    cost = tracker_for(None).cost_model
    sha = os.environ.get("SCANNER_COMMIT_SHA", "").lower()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Set SCANNER_COMMIT_SHA to the deployed revision")
    if (
        policy.policy_version != "rr-adaptive-exit-v1"
        or policy.partial_tp_r != 0.8
        or policy.partial_tp_fraction != 0.5
        or policy.min_net_risk_reward != 1.2
        or policy.wave_min_zone_atr != 0.10
        or not policy.require_retest_confirmation
        or not policy.partial_remainder_costs
        or not PAPER_TRACKER.enabled
        or PAPER_TRACKER.timeframe != "15m"
        or PAPER_TRACKER.max_active_per_symbol != 1
        or not book.enabled
        or book.initial_balance_usdt != 100
        or not 0 < book.risk_per_trade_pct <= 1
        or not 0 < book.max_margin_per_trade_pct <= 2.2
        or not 0 < book.max_depth_participation_pct <= 1
        or not book.require_rules_and_depth_for_capital
        or not book.require_closed_1m_for_capital
        or not book.scalp_capital_preflight
        or not book.correlation_limit_enabled
        or not book.correlation_fail_closed
        or LEARNING.auto_promote
        or POLICY_GOVERNANCE.auto_run_daily
    ):
        raise ValueError("A or governance settings do not match the PAPER trial")
    return {
        "commit": sha,
        "capture_configuration": identity()["configuration"],
        "settings": settings_id(cost, policy, book),
        "costs": asdict(cost),
        "config_hash": digest([asdict(policy), asdict(book), asdict(PAPER_TRACKER)]),
        "strategy": LEARNING.strategy_version,
        "policy": policy.policy_version,
    }


def legacy_configuration():
    """Keep the v1 trial lock and archived A/A v2 source schema unchanged."""
    return {k: v for k, v in configuration().items() if k != "capture_configuration"}


def terms(start, end, lift, opex, exchange, now):
    if (
        not 0 < now < start < end
        or start % DAY
        or end % DAY
        or not 30 <= (end - start) // DAY <= 365
        or not math.isfinite(lift)
        or lift <= 0
        or not math.isfinite(opex)
        or opex < 0
    ):
        raise ValueError(
            "Use future UTC midnights, 30–365 days, positive lift and non-negative cost"
        )
    return {
        "version": "paper-lab-v1",
        "created_ms": now,
        "start_ms": start,
        "end_ms": end,
        "lift_usdt_day": lift,
        "daily_cost": opex,
        "exchange": exchange,
        "source": legacy_configuration(),
        "pairs": PAIRS,
        "baseline": "A",
        "looks": 1,
        "tests": 9,
        "calibration": {"limit": ALPHA, "draws_per_null": 1000, "seed": SEED + 2},
        "alpha": ALPHA,
        "seed": SEED,
        "lower_bound": "minimum of basic circular bootstrap and nonoverlapping batch t",
        "block_days": BLOCK,
        "draws": DRAWS,
        "missing": "hold",
        "stress": STRESS,
        "minimum_funded": 200,
        "settlement_days": 30,
        "maximum_drawdown_pct": 10,
        "maximum_cvar_pct": 5,
        "capital": 100,
        "max_risk_pct": 1,
        "max_margin_pct": 2.2,
        "max_depth_pct": 1,
        "cost_cap_r": 0.2,
        "primary": "mean UTC settled USDT/day net of costs",
    }


def exclusive(path, value):
    text = json.dumps(value, sort_keys=True, allow_nan=False, indent=2)
    target = Path(path)
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        tmp = Path(directory) / "receipt"
        with tmp.open("x", encoding="utf-8") as handle:
            handle.write(text + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, target)


def register(path, **kwargs):
    plan = terms(**kwargs)
    lock = {"terms": plan, "sha256": digest(plan)}
    if Path(path).exists():
        raise FileExistsError(path)
    if not Path(path).parent.is_dir():
        raise FileNotFoundError(Path(path).parent)
    registry.reserve(lock)
    exclusive(path, lock)
    return lock


def load(path, expected):
    lock = json.loads(Path(path).read_text(encoding="utf-8"))
    p = lock["terms"]
    if p.get("version") != "paper-lab-v1":
        raise ValueError("Expected a v1 trial")
    if digest(p) != expected or expected != lock["sha256"]:
        raise ValueError("Trial digest mismatch")
    if (
        terms(
            p["start_ms"],
            p["end_ms"],
            p["lift_usdt_day"],
            p["daily_cost"],
            p["exchange"],
            p["created_ms"],
        )
        != p
    ):
        raise ValueError("Trial settings changed")
    if registry.registered(expected) != p:
        raise ValueError("Registered terms differ")
    return p


def bootstrap_weights(n):
    """Circular blocks keep edge days equally likely. Reuse draws across paired books."""
    rng = np.random.default_rng(SEED)
    starts = rng.integers(n, size=(DRAWS, math.ceil(n / BLOCK), 1))
    indexes = ((starts + np.arange(BLOCK)) % n).reshape(DRAWS, -1)[:, :n]
    weights = np.zeros((DRAWS, n), dtype=float)
    np.add.at(weights, (np.arange(DRAWS)[:, None], indexes), 1.0 / n)
    return weights


def lower_bound(values, weights):
    # Cast before reductions, with explicit tolerance at the zero null.
    v = np.asarray(values, dtype=float)
    if v.shape[0] != weights.shape[1] or not np.isfinite(v).all():
        raise ValueError("Incomplete daily series")
    low = 2 * v.mean(axis=0) - np.quantile(
        weights @ v, 1 - ALPHA, axis=0, method="higher"
    )
    # Small samples and dependence can make the basic bootstrap overconfident.
    # Also require the lower Student bound on contiguous, non-overlapping batches.
    from scipy.stats import t

    size = len(v) // BLOCK
    if size < 2:
        raise ValueError("At least two full blocks required")
    batches = np.array([part.mean(axis=0) for part in np.array_split(v, size)])
    penalty = t.ppf(1 - ALPHA, size - 1) * batches.std(axis=0, ddof=1) / math.sqrt(size)
    low = np.minimum(low, batches.mean(axis=0) - penalty)
    return np.where(abs(low) < 1e-12, 0.0, low)


def calibration(weights):
    """Empirical warning under prespecified nulls, not a proof of coverage."""
    n = weights.shape[1]
    rng = np.random.default_rng(SEED + 2)
    trials = 1000
    x = rng.choice([-1, 1], (n, trials))
    dependent = x.copy()
    for i in range(1, n):
        dependent[i] = np.where(rng.random(trials) < 0.45, dependent[i - 1], x[i])
    skew = 1 - rng.binomial(1, 0.2, (n, trials)) * 5
    rates = {}
    for name, matrix in (("integer", x), ("dependent", dependent), ("left_skew", skew)):
        rates[name] = float(np.mean(lower_bound(matrix, weights) > 0))
    # Even one pathological null precludes a positive recommendation.
    return {
        "null_trials": trials,
        "rejection_rates": rates,
        "limit": ALPHA,
        "passed": max(rates.values()) <= ALPHA
        and not lower_bound(np.zeros(n, dtype=int), weights),
    }


def quality(report):
    """The day-14 view contains no PnL, rankings, win rates or effect estimates."""
    return {
        "mode": "quality_only",
        "scope": report["scope"],
        "auto_promote": False,
        "books": {
            name: {
                "status": b["status"],
                "setups": b.get("setups"),
                "unknown": b.get("unknown"),
                "fills": b.get("fills"),
                "funded": b.get("funded"),
                "settlement_days": sum(
                    x["settlements"] > 0 for x in b.get("daily", [])
                ),
                "reconciled": b.get("reconciled"),
            }
            for name, b in report["books"].items()
        },
    }


def risk(book):
    equity = 100.0
    peak = equity
    losses = []
    drawdown = book.get("max_mark_drawdown_pct", 0.0)
    for row in book.get("daily", []):
        current = row["equity_usdt"]
        losses.append(100 * (equity - current) / max(equity, 1e-9))
        peak = max(peak, current)
        drawdown = max(drawdown, 100 * (peak - current) / peak)
        equity = current
    if not losses:
        return None
    tail = sorted(losses, reverse=True)
    mass = len(tail) * 0.05
    k = int(mass)
    cvar = (sum(tail[:k]) + (mass - k) * tail[k]) / mass
    return {"drawdown_pct": drawdown, "cvar95_pct": cvar}


def assess(book, days):
    reasons = []
    if (
        book.get("status") != "shadow"
        or not book.get("reconciled")
        or not book.get("cash_reconciled")
        or book.get("unknown")
        or [r["day"] for r in book.get("daily", [])] != days
    ):
        reasons.append("incomplete_or_unreconciled")
    if (
        book.get("funded", 0) < 200
        or sum(x["settlements"] > 0 for x in book.get("daily", [])) < 30
    ):
        reasons.append("insufficient_sample")
    metrics = risk(book)
    if (
        not metrics
        or metrics["drawdown_pct"] > 10
        or metrics["cvar95_pct"] > 5
        or book.get("max_entry_risk_pct", 0) > 1.0000001
    ):
        reasons.append("risk")
    if any(
        book.get("counts", {}).get(k)
        for k in (
            "missing_contract_size",
            "missing_marks",
            "blocked_equity",
            "unverified_funding",
        )
    ):
        reasons.append("incomplete_execution")
    return reasons, metrics


def evaluate(plan, report, stress):
    days = list(range(plan["start_ms"] // DAY, plan["end_ms"] // DAY))
    scope = report["scope"]
    source = plan["source"]
    reasons = []
    if (
        not report["parity"]["identical_A"]
        or report["parity"]["discrepancies"]
        or report["parity"]["cash"]["status"] != "matched"
    ):
        reasons.append("A_mismatch")
    if scope["commits"] != [source["commit"]] or scope["settings"] != [
        source["settings"]
    ]:
        reasons.append("version_or_settings")
    if any(
        scope.get(k)
        for k in (
            "unverified",
            "missing_days",
            "missing_recorded_intervals",
            "invalid_snapshots",
            "observation_losses",
            "missing_observation_days",
            "missing_class_snapshots",
            "mismatched_decisions",
        )
    ) or not scope.get("wave_batches"):
        reasons.append("coverage")
    continuity = scope.get("observation_continuity")
    if not continuity or not continuity["runs"] or continuity["issues"]:
        reasons.append("unverified_journal_continuity")
    audit = scope.get("reconciliation", {})
    if not audit.get("ledger_ok") or audit.get("pending_funding"):
        reasons.append("opening_ledger_or_funding")
    ledger = report["source"]["source_ledger"]
    if ledger["status"] != "ok" or ledger.get("pending_funding"):
        reasons.append("ledger_or_funding")
    weights = bootstrap_weights(len(days))
    check = calibration(weights)
    if not check["passed"]:
        reasons.append("null_calibration")
    verdicts = {}
    for name, control in PAIRS.items():
        problems = reasons.copy()
        metrics = {}
        bounds = {}
        comparisons = list(dict.fromkeys([control, "A"]))
        for version, trial in (("base", report), ("stress", stress)):
            if (trial["start_ms"], trial["end_ms"], trial["stress"]) != (
                plan["start_ms"],
                plan["end_ms"],
                version == "stress",
            ):
                raise ValueError("Mismatched trial windows")
            for branch in [name, *comparisons]:
                book = trial["books"][branch]
                blockers, limits = assess(book, days)
                metrics[version + "/" + branch] = limits
                problems.extend(f"{version}/{branch}/{k}" for k in blockers)
                if branch.startswith("K9"):
                    counts = book.get("changes", {}).get("counts", {})
                    if (
                        scope.get("invalid_blocked")
                        or not scope.get("blocked_attempts")
                        or any(
                            counts.get(k)
                            for k in (
                                "missing_blocker",
                                "missing_path",
                                "late_bars",
                                "late_exit_bars",
                                "invalid_snapshot",
                                "unverified_expiry",
                            )
                        )
                    ):
                        problems.append("replacement_coverage")

            def series(branch, trial=trial):
                return np.array(
                    [r["cash_usdt"] for r in trial["books"][branch].get("daily", [])],
                    dtype=float,
                )

            values = series(name)
            if len(values) != len(days):
                continue
            for other in comparisons:
                base = series(other)
                if len(base) != len(days):
                    continue
                if version == "stress":
                    if min(values.mean(), (values - base).mean()) <= 0:
                        problems.append("adverse_conditions")
                    continue
                absolute, delta = lower_bound(
                    np.column_stack((values, values - base)), weights
                )
                bounds[other] = {
                    "absolute_lower": float(absolute),
                    "delta_lower": float(delta),
                }
                if absolute <= 0 or delta <= plan["lift_usdt_day"]:
                    problems.append("lower_bound/" + other)
        verdicts[name] = {
            "status": "hold_A" if problems else "manual_paper_review",
            "reasons": sorted(set(problems)),
            "bounds_usdt_day": bounds,
            "risk": metrics,
        }
    return {"auto_promote": False, "calibration": check, "verdicts": verdicts}

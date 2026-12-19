"""Freeze operational evidence at registration. Never pause the active tracker."""

import hashlib
import json
import sqlite3
from dataclasses import asdict

from config import LIQUIDITY
from learning.portfolio import account_ledger
from learning.wave.entry import number


def settings_id(cost, policy, portfolio):
    # Whitelist only non-secret fields. Do not serialize the environment or account ID.
    values = {
        "cost": asdict(cost),
        "policy": {
            k: getattr(policy, k, None)
            for k in (
                "policy_version",
                "min_net_risk_reward",
                "wave_min_zone_atr",
                "entry_expiry_bars",
                "confirmation_max_bars",
                "require_retest_confirmation",
                "time_stop_bars",
                "time_stop_min_mfe_r",
                "partial_tp_fraction",
                "partial_tp_r",
                "break_even_trigger_r",
            )
        },
        "sizing": {
            k: getattr(portfolio, k, None)
            for k in (
                "risk_per_trade_pct",
                "max_total_open_risk_pct",
                "max_same_side_open_risk_pct",
                "max_depth_participation_pct",
                "max_margin_per_trade_pct",
                "max_daily_realized_loss_pct",
                "max_equity_drawdown_pct",
            )
        },
    }
    if LIQUIDITY.rank_price_direction and getattr(policy, "policy_version", "") == "rr-adaptive-v1":
        values["direction_rank"] = "signed-15m-1h-v1"
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def account_state(conn, tracker):
    try:
        check = account_ledger.reconcile(conn, tracker.portfolio.account_id)
        repair = conn.execute(
            "SELECT 1 FROM paper_trades WHERE status='DATA_REPAIR_PENDING' LIMIT 1"
        ).fetchone()
        digest = settings_id(tracker.cost_model, tracker.policy, tracker.portfolio.config)
        return {"ledger_ok": check["ok"], "pending_gap": bool(repair), "settings_sha256": digest}
    except (sqlite3.Error, AttributeError, ValueError, TypeError, KeyError):
        return {"ledger_ok": None, "pending_gap": None, "settings_sha256": None}


def evidence(state, clock, bundle, tf, signal, decided):
    from config import DATA_QUALITY

    report = (getattr(bundle, "quality_reports", None) or {}).get(tf)
    reasons = []
    if state["ledger_ok"] is not True:
        reasons.append("ledger_unverified")
    if state["pending_gap"] is not False:
        reasons.append("unresolved_gap")
    if not state["settings_sha256"]:
        reasons.append("settings_unknown")
    if not isinstance(clock, dict) or clock.get("accepted") is not True:
        reasons.append("server_clock_unverified")
    elif (
        number(clock.get("sampled_at_ms")) is None
        or not 0
        <= decided - float(clock["sampled_at_ms"])
        <= DATA_QUALITY.server_time_refresh_seconds * 1000
        or abs(number(clock.get("offset_ms")) or 0) > DATA_QUALITY.clock_skew_warn_ms
    ):
        reasons.append("server_clock_stale_or_skewed")
    if (
        getattr(report, "valid", False) is not True
        or getattr(report, "last_close_ms", None) != signal
        or getattr(report, "missing_intervals", 0)
    ):
        reasons.append("entry_frame_unverified")
    return dict(**state, shadow_blocks=reasons)


BUCKET = 900000


def record_interval(store, exchange, strategy, policy, stamp, clock, universe, timeframe, update):
    """Positive coverage only. A restart can never duplicate a quarter hour."""
    if not isinstance(clock, dict) or clock.get("accepted") is not True or update.get("data_gap"):
        return
    reports = [
        (getattr(bundle, "quality_reports", None) or {}).get(timeframe) for bundle in universe.values()
    ]
    # A single healthy symbol cannot certify the entire quarter-hour for
    # paired daily returns. Incomplete coverage does not stop the tracker.
    if not reports or not all(getattr(r, "valid", False) and not getattr(r, "missing_intervals", 0)
                              for r in reports):
        return
    with store._connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO wave_scan_intervals VALUES (?,?,?,?)",
            (exchange, strategy, policy, stamp // BUCKET * BUCKET),
        )

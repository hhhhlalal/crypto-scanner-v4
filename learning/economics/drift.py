"""Bounded prospective drift diagnostics and durable shadow refresh claims.

The reference is a frozen early forward cohort of the SAME model. A drift
alarm is an operational diagnostic, not a statistical proof or promotion
gate. Only fresh, fully observed paper cohorts can request retraining.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np

from config import DRIFT, ECONOMIC_LEARNING, FEEDBACK, LEARNING, TRADE_LIFECYCLE
from learning.training.feedback_store import FeedbackStore
from learning.governance.policy_registry import encode

VERSION = "prospective-drift-v1"
FEATURES = ("trend_score", "adx_1h", "bb_bandwidth_pctile_1h", "relative_volume",
            "setup_score", "side_long", "planned_rr1", "entry_distance_atr",
            "stop_distance_atr", "spread_bps_signal")
HOUR = 3_600_000


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()[:24]


def load_latest_drift(store, strategy, policy=TRADE_LIFECYCLE.policy_version):
    raw = store.get_metadata(f"economic_drift_latest:{strategy}:{policy}")
    return json.loads(raw) if raw else None


def ks_distance(reference, recent):
    """Two empirical CDFs; tied values are counted together, no p-value."""
    a, b = np.sort(reference), np.sort(recent)
    points = np.unique(np.concatenate((a, b)))
    return float(np.max(np.abs(np.searchsorted(a, points, side="right")/len(a)
                               - np.searchsorted(b, points, side="right")/len(b))))


def _finite(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


class EconomicDriftMonitor:
    def __init__(self, store, learning=LEARNING, economic=ECONOMIC_LEARNING,
                 lifecycle=TRADE_LIFECYCLE, config=DRIFT):
        config.validate()
        self.store, self.learning, self.economic = store, learning, economic
        self.lifecycle, self.config = lifecycle, config
        self.registry = f"economic:{economic.target_version}:{learning.strategy_version}:{lifecycle.policy_version}"
        self.training_key = f"last_economic_training_at_ms:{self.registry.replace(':', '|')}"
        FeedbackStore(store)
        with store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS economic_drift_state (
                    scope TEXT PRIMARY KEY, reference_json TEXT,
                    state_json TEXT NOT NULL, updated_at_ms INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS economic_refresh_attempts (
                    attempt_id TEXT PRIMARY KEY, registry_key TEXT NOT NULL,
                    scope TEXT NOT NULL, evidence_id TEXT NOT NULL,
                    started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER,
                    status TEXT NOT NULL, result_json TEXT,
                    UNIQUE(scope,evidence_id));
                CREATE INDEX IF NOT EXISTS ix_economic_refresh_registry
                    ON economic_refresh_attempts(registry_key,started_at_ms);
            """)

    def _active(self, now):
        from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor

        from learning.training.model_bundles import active_paths
        paths = active_paths(self.economic)
        meta = EconomicSetupPredictor.load_pair_metadata(*paths)
        schema = hashlib.sha256("|".join(ECONOMIC_FEATURE_ORDER).encode()).hexdigest()[:16]
        trained = meta.get("trained_at_ms")
        if (not all(Path(path).is_file() for path in paths) or not meta.get("run_id")
                or meta.get("model_role") != "economic_setup_shadow_two_stage"
                or meta.get("strategy_version") != self.learning.strategy_version
                or meta.get("plan_policy_version") != self.lifecycle.policy_version
                or meta.get("target_version") != self.economic.target_version
                or meta.get("feature_order") != list(ECONOMIC_FEATURE_ORDER)
                or meta.get("feature_schema_hash") != schema
                or not _finite(trained) or not 0 < trained <= now):
            return {}
        return meta

    def _scope(self, meta):
        return digest([VERSION, self.registry, meta["run_id"], meta["trained_at_ms"],
                       meta["feature_schema_hash"], meta.get("payoff"), asdict(self.config)])

    def _load(self, conn, meta, now, *, first):
        # Read N+1 BEFORE the label join, using a model-scoped index. Drop a
        # boundary timestamp if its group was truncated; never split a scan.
        order = "ASC" if first else "DESC"
        rows = conn.execute(f"""WITH window AS (
            SELECT p.*,s.status FROM feedback_predictions p
            JOIN feedback_progress s USING(prediction_id)
            WHERE p.strategy_version=? AND p.policy_version=? AND p.source='paper_forward'
              AND p.model_run_id=? AND p.recorded_at_ms<=?
            ORDER BY p.signal_time_ms {order},p.prediction_id {order} LIMIT ?)
            SELECT w.*,l.target,l.value,l.available_at_ms,l.recorded_at_ms AS label_recorded,
              l.provenance FROM window w LEFT JOIN feedback_labels l USING(prediction_id)
            ORDER BY w.signal_time_ms {order},w.prediction_id {order}""",
            (self.learning.strategy_version, self.lifecycle.policy_version, meta["run_id"],
             now, self.config.window_predictions+1)).fetchall()
        grouped = {}
        for raw in rows:
            row = dict(raw)
            pred = grouped.setdefault(row["prediction_id"], {**row, "labels": {}})
            if row["target"]:
                pred["labels"][row["target"]] = {k: row[k] for k in
                    ("value", "available_at_ms", "label_recorded", "provenance")}
        values = list(grouped.values())
        if len(values) > self.config.window_predictions:
            boundary = values[-1]["signal_time_ms"]
            values = [r for r in values[:-1] if r["signal_time_ms"] != boundary]
        return sorted(values, key=lambda r: (r["signal_time_ms"], r["prediction_id"]))

    def _valid(self, row, meta, now):
        try:
            snapshot = json.loads(row["snapshot_json"])
            forecast, labels = snapshot["forecast"], row["labels"]
            if (row["forecast_status"] != "valid" or row["status"] != "complete"
                    or row["horizon_end_ms"] > now
                    or snapshot["model_run_id"] != meta["run_id"]
                    or snapshot["model_trained_at_ms"] != meta["trained_at_ms"]
                    or snapshot["feature_schema_hash"] != meta["feature_schema_hash"]
                    or snapshot["target_version"] != meta["target_version"]
                    or not row["signal_time_ms"] <= row["recorded_at_ms"] < row["horizon_end_ms"]
                    or not meta["trained_at_ms"] <= snapshot["prediction_time_ms"] <= row["recorded_at_ms"]
                    or not row["signal_time_ms"] <= snapshot["prediction_time_ms"]
                    or not all(_finite(forecast[k]) for k in ("fill", "profit", "utility"))
                    or not all(0 <= forecast[k] <= 1 for k in ("fill", "profit"))
                    or not all(_finite(snapshot["features"].get(k)) for k in FEATURES)
                    or not {"fill", "utility"}.issubset(labels)):
                return None
            payoff = meta.get("payoff")
            if payoff and (snapshot.get("payoff") or {}).get("fingerprint") != payoff.get("fingerprint"):
                return None
            for label in labels.values():
                if (label["provenance"] != "paper_tracker_observation" or not _finite(label["value"])
                        or not row["recorded_at_ms"] <= label["available_at_ms"] <= label["label_recorded"] <= now):
                    return None
            fill, utility = labels["fill"]["value"], labels["utility"]["value"]
            if (fill not in (0, 1) or (fill == 0 and (utility != 0 or "profit" in labels))
                    or (fill == 1 and ("profit" not in labels or labels["profit"]["value"] != float(utility > 0)))):
                return None
            if (labels["fill"]["available_at_ms"] > labels["utility"]["available_at_ms"]
                    or (fill and labels["profit"]["available_at_ms"] != labels["utility"]["available_at_ms"])):
                return None
            return {"id": row["prediction_id"], "time": row["signal_time_ms"],
                    "recorded": row["recorded_at_ms"], "horizon": row["horizon_end_ms"],
                    "symbol": row["symbol"], "forecast": forecast,
                    "features": {k: snapshot["features"][k] for k in FEATURES},
                    "regime": snapshot.get("regime", "unknown"), "labels": labels}
        except (KeyError, TypeError, ValueError):
            return None

    def _cohort(self, rows, meta, now):
        mature = [r for r in rows if r["horizon_end_ms"] <= now]
        valid = [p for r in mature if (p := self._valid(r, meta, now)) is not None]
        filled = [p for p in valid if p["labels"]["fill"]["value"] == 1]
        issues = []
        if len(valid) < self.config.min_samples:
            issues.append("insufficient_samples")
        if len(valid) != len(mature) or not mature:
            issues.append("incomplete_or_invalid_paper_evidence")
        if (len({p["time"] for p in valid}) < self.config.min_signal_times
                or len({p["time"]//86_400_000 for p in valid}) < self.config.min_signal_days):
            issues.append("insufficient_time_diversity")
        report = {"captured": len(rows), "mature": len(mature), "scored": len(valid),
                  "coverage": len(valid)/len(mature) if mature else 0.0,
                  "filled": len(filled), "issues": issues,
                  "profit_brier_eligible": len(filled) >= self.config.min_filled,
                  "signal_times": len({p["time"] for p in valid}),
                  "signal_days": len({p["time"]//86_400_000 for p in valid}),
                  "symbols": len({p["symbol"] for p in valid})}
        if valid:
            report.update(start_ms=valid[0]["time"], end_ms=valid[-1]["time"],
                horizon_end_ms=max(p["horizon"] for p in valid),
                fill_brier=float(np.mean([(p["forecast"]["fill"]-p["labels"]["fill"]["value"])**2 for p in valid])),
                utility_mae_r=float(np.mean([abs(p["forecast"]["utility"]-p["labels"]["utility"]["value"]) for p in valid])),
                profit_brier=float(np.mean([(p["forecast"]["profit"]-p["labels"]["profit"]["value"])**2 for p in filled])) if filled else None,
                regimes=dict(Counter(p["regime"] for p in valid)))
        return report, valid

    def run(self, *, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        report = {"version": VERSION, "generated_at_ms": now, "strategy_version": self.learning.strategy_version,
                  "policy_version": self.lifecycle.policy_version, "source": "paper_forward",
                  "status": "disabled", "window_limit": self.config.window_predictions,
                  "safety": "shadow_refresh_only_existing_training_and_promotion_gates",
                  "adaptation": {"eligible": False, "reason": "disabled"},
                  "limitations": ["Diagnostics on correlated captured paper setups, not statistical proof of drift.",
                      "The early forward reference may already be poor; stable does not mean profitable.",
                      "Recent windows may overlap; confirmations require fresh signal cohorts."]}
        if self.config.enabled:
            meta = self._active(now)
            if meta:
                report.update(model_run_id=meta["run_id"], scope=self._scope(meta))
                self._evaluate(report, meta, now)
            else:
                report.update(status="no_compatible_active_model",
                              adaptation={"eligible": False, "reason": "no_compatible_active_model"})
        if "clock_reversed" not in report.get("blocked_reasons", []):
            self.store.set_metadata(f"economic_drift_latest:{self.learning.strategy_version}:{self.lifecycle.policy_version}", encode(report))
        return report

    def _evaluate(self, report, meta, now):
        # A short transaction serializes reference freezing and confirmations.
        # At most 2*(N+1) predictions and three labels each, no API or training.
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            raw = conn.execute("SELECT * FROM economic_drift_state WHERE scope=?", (report["scope"],)).fetchone()
            state = json.loads(raw["state_json"]) if raw else {}
            reference = json.loads(raw["reference_json"]) if raw and raw["reference_json"] else None
            early_rows = self._load(conn, meta, now, first=True) if reference is None else []
            recent_rows = self._load(conn, meta, now, first=False)
            recent, points = self._cohort(recent_rows, meta, now)
            report["recent"] = recent
            reasons = list(recent["issues"])
            if reference is None:
                early, early_points = self._cohort(early_rows, meta, now)
                # Freeze only a full window (including complete boundary groups),
                # once every captured member has passed its full horizon.
                if (not early["issues"] and len(early_rows) >= self.config.min_samples
                        and early["mature"] == early["captured"]):
                    reference = {"summary": early, "points": early_points}
                else:
                    report["reference"] = early
                    reasons.append("reference_not_ready")
            if reference:
                baseline = reference["summary"]
                report["reference"] = baseline
                if recent.get("start_ms", 0) <= baseline["horizon_end_ms"]:
                    reasons.append("overlapping_reference_and_recent")
            if not points or now - recent.get("horizon_end_ms", 0) > self.config.max_age_hours*HOUR:
                reasons.append("stale_evidence")
            if raw and now < raw["updated_at_ms"]:
                reasons.append("clock_reversed")
            report["blocked_reasons"] = list(dict.fromkeys(reasons))
            if "clock_reversed" in reasons:
                report.update(status="insufficient_evidence", confirmations=0,
                              adaptation={"eligible": False, "reason": "clock_reversed"})
                return
            if reasons:
                report.update(status="insufficient_evidence", confirmations=0)
                # Invalid/stale evidence breaks a sequence; same old evidence
                # cannot later restore confirmations without new signal times.
                state["confirmations"] = 0
            else:
                shifts = {key: ks_distance([p["features"][key] for p in reference["points"]],
                                           [p["features"][key] for p in points]) for key in FEATURES}
                shifted = [k for k, v in shifts.items() if v >= self.config.feature_ks_threshold]
                mae_delta = recent["utility_mae_r"]-baseline["utility_mae_r"]
                degraded = {
                    "utility_mae": mae_delta >= max(self.config.mae_increase_r,
                                                    baseline["utility_mae_r"]*self.config.mae_relative_increase),
                    "fill_brier": recent["fill_brier"]-baseline["fill_brier"] >= self.config.brier_increase,
                    "profit_brier": (recent["profit_brier_eligible"] and baseline["profit_brier_eligible"]
                                     and recent["profit_brier"]-baseline["profit_brier"] >= self.config.brier_increase)}
                alarm = any(degraded.values())
                fresh = [p for p in points if p["time"] > state.get("last_end_ms", 0)]
                advanced = (len(fresh) >= self.config.min_new_labels
                            and len({p["time"] for p in fresh}) >= self.config.min_signal_times)
                if not alarm:
                    state.update(confirmations=0, last_end_ms=recent["end_ms"])
                elif advanced:
                    state.update(confirmations=min(self.config.confirmations, state.get("confirmations", 0)+1),
                                 last_end_ms=recent["end_ms"])
                confirmed = alarm and state.get("confirmations", 0) >= self.config.confirmations
                evidence = digest([report["scope"], [p["id"] for p in points]])
                report.update(status="drift_confirmed" if confirmed else "drift_watch" if alarm else "input_shift" if shifted else "stable",
                    confirmations=state.get("confirmations", 0), required_confirmations=self.config.confirmations,
                    confirmation_advanced=advanced and alarm, fresh_signal_predictions=len(fresh),
                    evidence_id=evidence, feature_ks=shifts,
                    shifted_features=shifted,
                    degraded_metrics=[k for k, v in degraded.items() if v], utility_mae_increase_r=mae_delta)
            last_training = conn.execute("SELECT value FROM learning_metadata WHERE key=?", (self.training_key,)).fetchone()
            last_at = max(int(last_training[0]) if last_training else 0, int(meta["trained_at_ms"]))
            latest = conn.execute("SELECT * FROM economic_refresh_attempts WHERE registry_key=? ORDER BY started_at_ms DESC LIMIT 1",
                                  (self.registry,)).fetchone()
            evidence_after = max(last_at, latest["started_at_ms"] if latest else 0)
            new_labels = sum(p["labels"]["utility"]["available_at_ms"] > evidence_after for p in points)
            report["adaptation"] = self._eligibility(report, last_at, latest, new_labels, now)
            state["report"] = report
            conn.execute("""INSERT INTO economic_drift_state VALUES (?,?,?,?) ON CONFLICT(scope)
                DO UPDATE SET reference_json=excluded.reference_json,state_json=excluded.state_json,
                  updated_at_ms=MAX(updated_at_ms,excluded.updated_at_ms)""",
                (report["scope"], encode(reference) if reference else None, encode(state), now))

    def _eligibility(self, report, last_at, latest, new_labels, now):
        cooldown = max(24, self.config.refresh_cooldown_hours, self.economic.retrain_interval_hours)*HOUR
        eligible_at = max(last_at, latest["started_at_ms"] if latest else 0)+cooldown
        if (not self.config.auto_refresh or not FEEDBACK.enabled or not self.learning.enabled
                or self.learning.mode == "live" or not self.economic.enabled
                or self.economic.mode != "shadow" or not self.economic.auto_train):
            reason = "auto_refresh_disabled"
        elif report["status"] != "drift_confirmed":
            reason = "drift_not_confirmed"
        elif now < eligible_at:
            reason = "refresh_cooldown"
        elif latest and latest["scope"] == report.get("scope") and latest["evidence_id"] == report.get("evidence_id"):
            reason = "evidence_already_attempted"
        elif new_labels < self.config.min_new_labels:
            reason = "not_enough_new_mature_paper_labels"
        else:
            reason = "ready_for_gated_shadow_refresh"
        return {"eligible": reason == "ready_for_gated_shadow_refresh", "reason": reason,
                "new_mature_paper_labels": new_labels, "minimum_new_labels": self.config.min_new_labels,
                "cooldown_hours": cooldown//HOUR, "eligible_after_ms": eligible_at,
                "last_training_at_ms": last_at,
                "latest_attempt": {k: latest[k] for k in ("attempt_id", "status", "started_at_ms", "finished_at_ms")} if latest else None}

    def claim_refresh(self, report, *, now_ms=None):
        """Claim one evidence set; recheck active identity/cooldown under a lock."""
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        meta = self._active(now)
        if not self.config.enabled or not meta or self._scope(meta) != report.get("scope"):
            return None
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            raw = conn.execute("SELECT state_json FROM economic_drift_state WHERE scope=?", (report["scope"],)).fetchone()
            saved = json.loads(raw[0]).get("report", {}) if raw else {}
            if (saved.get("evidence_id") != report.get("evidence_id")
                    or not 0 <= now-saved.get("generated_at_ms", 0) <= HOUR):
                return None
            last = conn.execute("SELECT value FROM learning_metadata WHERE key=?", (self.training_key,)).fetchone()
            last_at = max(int(last[0]) if last else 0, int(meta["trained_at_ms"]))
            if last_at != saved.get("adaptation", {}).get("last_training_at_ms"):
                return None
            latest = conn.execute("SELECT * FROM economic_refresh_attempts WHERE registry_key=? ORDER BY started_at_ms DESC LIMIT 1",
                                  (self.registry,)).fetchone()
            if not self._eligibility(saved, last_at, latest, saved["adaptation"]["new_mature_paper_labels"], now)["eligible"]:
                return None
            attempt = digest([self.registry, report["scope"], saved["evidence_id"]])
            cursor = conn.execute("""INSERT OR IGNORE INTO economic_refresh_attempts
                (attempt_id,registry_key,scope,evidence_id,started_at_ms,status) VALUES (?,?,?,?,?,'running')""",
                (attempt, self.registry, report["scope"], saved["evidence_id"], now))
            if cursor.rowcount:
                # Normal auto-training must also respect a recent refresh
                # attempt, including failures, disabled monitor or model reset.
                conn.execute("""INSERT INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at_ms=excluded.updated_at_ms""",
                    (f"last_economic_refresh_attempt_at_ms:{self.registry}", str(now), now))
            return attempt if cursor.rowcount else None

    def finish_refresh(self, attempt, result, *, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        status = "trained" if result.get("status") == "trained_shadow" else "failed" if result.get("status") == "error" else "skipped"
        with self.store._connect() as conn:
            conn.execute("""UPDATE economic_refresh_attempts SET status=?,finished_at_ms=?,result_json=?
                WHERE attempt_id=? AND registry_key=? AND status='running'""",
                (status, now, encode({k: result.get(k) for k in ("status", "reason", "decision_reason", "run_id", "promoted")}),
                 attempt, self.registry))

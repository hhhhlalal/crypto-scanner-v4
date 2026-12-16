"""Bounded prospective evaluation of immutable, pre-outcome forecasts."""
from __future__ import annotations

import json
import math
import time
from collections import Counter

from config import ACTIVE_LEARNING, ECONOMIC_LEARNING, FEEDBACK, LEARNING, TRADE_LIFECYCLE
from learning.governance.policy_registry import encode


def load_latest_feedback(store, strategy, policy=TRADE_LIFECYCLE.policy_version):
    raw = store.get_metadata(f"feedback_latest:{strategy}:{policy}")
    return json.loads(raw) if raw else None


def _mean(values):
    return sum(values)/len(values) if values else None


def _probability_metrics(pairs):
    bins = []
    for index in range(5):
        bucket = [(p, y) for p, y in pairs if min(4, int(p*5)) == index]
        bins.append({"lower": index/5, "upper": (index+1)/5, "n": len(bucket),
                     "predicted": _mean([p for p, _ in bucket]),
                     "observed": _mean([y for _, y in bucket])})
    return {"n": len(pairs), "brier": _mean([(p-y)**2 for p, y in pairs]),
            "log_loss": _mean([-y*math.log(max(1e-12, p))
                                -(1-y)*math.log(max(1e-12, 1-p)) for p, y in pairs]),
            "reliability_bins": bins}


def _payoff_metrics(rows):
    pairs = [(row["snapshot"]["payoff"], row["labels"]["utility"]["value"]) for row in rows
             if (row["snapshot"].get("payoff") or {}).get("status") == "valid"]
    bands = [(p, y) for p, y in pairs if p["lower_r"] is not None and p["upper_r"] is not None]
    return {"samples": len(pairs), "mode_counts": dict(Counter(p["mode"] for p, _ in pairs)),
        "mae_r": _mean([abs(p["expected_r"]-y) for p, y in pairs]),
        "global_baseline_mae_r": _mean([abs(p["baseline_r"]-y) for p, y in pairs]),
        "interval_samples": len(bands),
        "interval_coverage": _mean([float(p["lower_r"] <= y <= p["upper_r"]) for p, y in bands]),
        "interval_mean_width_r": _mean([p["upper_r"]-p["lower_r"] for p, _ in bands]),
        "interval_levels": sorted({p["interval_level"] for p, _ in bands}),
        "interpretation": "prediction_band_for_individual_paper_returns_not_profit_confidence"}


class FeedbackEvaluator:
    def __init__(self, store, learning_config=LEARNING, lifecycle=TRADE_LIFECYCLE,
                 config=FEEDBACK):
        self.store, self.learning, self.lifecycle, self.config = store, learning_config, lifecycle, config

    def _load(self, source, now):
        # The limit applies before joining up to three labels per prediction.
        with self.store._connect() as conn:
            rows = conn.execute("""WITH recent AS (
                SELECT p.*,s.status,s.reason FROM feedback_predictions p
                JOIN feedback_progress s USING(prediction_id)
                WHERE p.strategy_version=? AND p.policy_version=? AND p.source=? AND p.recorded_at_ms<=?
                ORDER BY p.signal_time_ms DESC,p.prediction_id DESC LIMIT ?)
                SELECT r.*,l.target,l.value,l.available_at_ms,l.recorded_at_ms AS label_recorded_at_ms
                FROM recent r LEFT JOIN feedback_labels l ON l.prediction_id=r.prediction_id
                  AND l.available_at_ms<=? AND l.recorded_at_ms<=?""",
                (self.learning.strategy_version, self.lifecycle.policy_version, source, now,
                 self.config.report_max_predictions, now, now)).fetchall()
        grouped = {}
        for raw in rows:
            row = dict(raw)
            pred = grouped.setdefault(row["prediction_id"], {**row,
                "snapshot": json.loads(row["snapshot_json"]), "labels": {}})
            if row["target"]:
                pred["labels"][row["target"]] = {"value": row["value"], "available": row["available_at_ms"],
                                                "recorded": row["label_recorded_at_ms"]}
        return list(grouped.values())

    def _model_report(self, rows, now, *, with_sampling=True):
        mature = [row for row in rows if row["horizon_end_ms"] <= now]
        complete = [row for row in mature if row["status"] == "complete" and "utility" in row["labels"]]
        predicted = [row for row in complete if row["forecast_status"] == "valid"]
        pairs = {target: [(row["snapshot"]["forecast"][target], row["labels"][target]["value"])
                          for row in predicted if target in row["labels"]]
                 for target in ("fill", "profit", "utility")}
        # Missing/unresolved labels stay in the denominator. Waiting for the
        # whole horizon avoids grading only fast fills or fast exits.
        coverage = len(complete)/len(mature) if mature else 0.0
        report = {"captured": len(rows), "latest_capture_ms": max(row["recorded_at_ms"] for row in rows),
                "mature": len(mature), "terminal": len(complete),
                "terminal_coverage": coverage, "scored_forecasts": len(predicted),
                "forecast_coverage": len(predicted)/len(mature) if mature else 0.0,
                "status": ("descriptive_only" if len(predicted) >= self.config.min_report_labels
                           and coverage == 1 else "insufficient_or_incomplete_evidence"),
                "promotion_evidence": False,
                "fill": _probability_metrics(pairs["fill"]),
                "profit_given_fill": _probability_metrics(pairs["profit"]),
                "payoff": _payoff_metrics(predicted),
                "utility": {"n": len(pairs["utility"]),
                    "mean_predicted_r": _mean([p for p, _ in pairs["utility"]]),
                    "mean_observed_r": _mean([y for _, y in pairs["utility"]]),
                    "mae_r": _mean([abs(p-y) for p, y in pairs["utility"]])},
                "all_terminal_mean_net_r": _mean([row["labels"]["utility"]["value"] for row in complete]),
                "signal_times": len({row["signal_time_ms"] for row in complete}),
                "symbols": len({row["symbol"] for row in complete}),
                "signal_days": len({row["signal_time_ms"]//86_400_000 for row in complete})}
        if with_sampling:
            lanes = {}
            for row in rows:
                sampling = row["snapshot"].get("active_learning") or {}
                key = ":".join(str(sampling.get(k) or "legacy") for k in ("selector_version", "config_fingerprint", "lane"))
                lanes.setdefault(key, []).append(row)
            report["sampling_lanes"] = {key: self._model_report(group, now, with_sampling=False) for key, group in lanes.items()}
        return report

    def _source_report(self, source, rows, now):
        models = {}
        for row in rows:
            models.setdefault(row["model_run_id"] or "unavailable", []).append(row)
        labels = [(row, target, label) for row in rows for target, label in row["labels"].items()]
        return {"source": source, "window_predictions": len(rows),
                "window_limit": self.config.report_max_predictions,
                "status_counts": dict(Counter(row["status"] for row in rows)),
                "forecast_status_counts": dict(Counter(row["forecast_status"] for row in rows)),
                "quarantine_reasons": dict(Counter(row["reason"] for row in rows if row["status"] == "quarantined")),
                "rejection_reasons": dict(Counter(reason for row in rows for reason in row["snapshot"]["rejection_reasons"])),
                "early_feedback": {
                    "provisional": True, "note": "Delayed labels bias early rates; do not use for promotion.",
                    "labels": dict(Counter(target for _, target, _ in labels)),
                    "mean_observation_to_label_seconds": _mean([(l["recorded"]-l["available"])/1000 for _, _, l in labels]),
                    "mean_signal_to_fill_label_seconds": _mean([(l["recorded"]-r["signal_time_ms"])/1000
                                                                for r, target, l in labels if target == "fill"])},
                "models": {run: self._model_report(group, now) for run, group in models.items()}}

    def run(self, *, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        with self.store._connect() as conn:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_predictions'").fetchone()
        sources = {source: self._source_report(source, self._load(source, now) if exists else [], now)
                   for source in ("paper_forward", "rejected_shadow")}
        online = []
        if exists:
            with self.store._connect() as conn:
                rows = conn.execute("""SELECT * FROM feedback_statistics
                    WHERE strategy_version=? AND policy_version=?
                    ORDER BY last_label_id DESC LIMIT ?""", (self.learning.strategy_version,
                    self.lifecycle.policy_version, self.config.stats_batch_size)).fetchall()
            for raw in rows:
                row = dict(raw)
                online.append({"source": row["source"], "model_run_id": row["model_run_id"],
                    "regime_version": row["regime_version"],
                    "regime": row["regime"], "target": row["target"], "n": row["n"],
                    "mean_observed": row["sum_value"]/row["n"],
                    "beta_posterior_mean": (row["sum_value"]+1)/(row["n"]+2) if row["target"] != "utility" else None,
                    "prediction_n": row["prediction_n"],
                    "mean_squared_error": row["squared_error"]/row["prediction_n"] if row["prediction_n"] else None})
        report = {"status": "ok" if any(s["window_predictions"] for s in sources.values()) else "no_data",
                  "feedback_enabled": self.config.enabled,
                  "generated_at_ms": now, "strategy_version": self.learning.strategy_version,
                  "policy_version": self.lifecycle.policy_version,
                  "evaluation_kind": "prospective_captured_forecasts_mature_cohorts",
                  "safety": "paper_read_only_diagnostics_no_model_or_capital_change",
                  "sources": sources,
                  "incremental_diagnostics": {"provisional": True, "model_weights_changed": False,
                      "scope": "Lifetime processed labels; may include observations later quarantined. Not promotion evidence.",
                      "partitions": online, "partition_limit": self.config.stats_batch_size},
                  "limitations": ["Paper returns are simulated, not real trading profit.",
                      "Latest bounded capture window; uncaptured setups have no forward evidence.",
                      "Rejected setups use capped, selection-biased active/hash sampling and OHLCV counterfactual labels.",
                      "No pooling across models or sources; correlated signals are not independent trials."]}
        raw = self.store.get_metadata(f"feedback_worker_latest:{self.learning.strategy_version}")
        report["worker"] = json.loads(raw) if raw else None
        if report["worker"] and report["worker"].get("policy_version") != self.lifecycle.policy_version:
            report["worker"] = None
        raw = self.store.get_metadata(f"feedback_capture_latest:{self.learning.strategy_version}:{self.lifecycle.policy_version}")
        report["latest_capture"] = json.loads(raw) if raw else None
        rejected = sources["rejected_shadow"]
        registry = f"economic:{ECONOMIC_LEARNING.target_version}:{self.learning.strategy_version}:{self.lifecycle.policy_version}".replace(':', '|')
        training = self.store.get_metadata(f"active_learning_training:{registry}")
        report["active_learning"] = {
            "status": "ok" if rejected["window_predictions"] else "no_data",
            "generated_at_ms": now, "strategy_version": self.learning.strategy_version,
            "policy_version": self.lifecycle.policy_version, "source": "rejected_shadow",
            "enabled": ACTIVE_LEARNING.enabled, "training_enabled": ACTIVE_LEARNING.training_enabled,
            "latest_selection": (report["latest_capture"] or {}).get("active_learning"),
            "window_predictions": rejected["window_predictions"], "status_counts": rejected["status_counts"],
            "models": {run: {"latest_capture_ms": value["latest_capture_ms"],
                       "lanes": value["sampling_lanes"]} for run, value in rejected["models"].items()},
            "last_training_usage": json.loads(training) if training else None,
            "promotion_evidence": False,
            "interpretation": "Descriptive, per-model/per-selector cohorts; exploration is not an unbiased control trial."
        }
        self.store.set_metadata(f"feedback_latest:{self.learning.strategy_version}:{self.lifecycle.policy_version}", encode(report))
        return report

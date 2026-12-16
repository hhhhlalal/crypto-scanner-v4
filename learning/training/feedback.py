"""Causal feedback capture and bounded resolution; never changes a trade."""
from __future__ import annotations

import json
import time
from collections import Counter
from types import SimpleNamespace

from config import ACTIVE_LEARNING, ECONOMIC_LEARNING, FEEDBACK, LEARNING, PAPER_TRACKER, TRADE_LIFECYCLE
from learning.training.active_learning import ActivePaperSampler, feature_hash
from learning.backtest import CostModel
from learning.data_quality import timeframe_to_milliseconds
from learning.execution.replay import closed_bar_prefix, finite, fingerprint, load_paths, policy_snapshot
from learning.training.feedback_store import FeedbackStore
from learning.evaluation.outcome_analyzer import FILLED_STATUSES, NO_FILL_STATUSES
from learning.governance.policy_registry import encode
from learning.regime import classify_regime
from learning.trade_lifecycle import simulate_retest_plan


def forecast_snapshot(score, now, signal=0):
    forecast = {key: finite(getattr(score, field, None)) for key, field in (
        ("fill", "economic_fill_probability"), ("profit", "economic_profit_probability"),
        ("utility", "economic_expected_net_r"))}
    predicted = finite(getattr(score, "economic_prediction_time_ms", None))
    trained = finite(getattr(score, "economic_model_trained_at_ms", None))
    run_id = str(getattr(score, "economic_model_run_id", "") or "")
    schema = str(getattr(score, "economic_feature_schema_hash", "") or "")
    target = str(getattr(score, "economic_target_version", "") or "")
    if (not run_id or not schema or not target or trained is None or predicted is None
            or trained <= 0 or not trained <= predicted <= now or predicted < signal):
        status = "missing_or_invalid_provenance"
    elif (getattr(score, "economic_prediction_mode", None) != "shadow"
          or any(value is None for value in forecast.values())
          or any(not 0 <= forecast[key] <= 1 for key in ("fill", "profit"))):
        status = "missing_or_invalid_prediction"
    else:
        status = "valid"
    raw_payoff = getattr(score, "economic_payoff", None)
    payoff = None
    if isinstance(raw_payoff, dict):
        payoff = {key: finite(raw_payoff.get(key)) for key in
                  ("win_r", "loss_r", "expected_r", "baseline_r", "lower_r", "upper_r", "interval_level")}
        payoff.update({key: str(raw_payoff.get(key) or "") for key in ("mode", "version", "fingerprint")})
        valid = (all(payoff[key] is not None for key in ("win_r", "loss_r", "expected_r", "baseline_r"))
                 and payoff["win_r"] >= 0 and payoff["loss_r"] <= 0
                 and payoff["mode"] in {"conditional_ridge", "constant_fallback", "legacy_global"}
                 and bool(payoff["version"]) and (payoff["mode"] == "legacy_global" or bool(payoff["fingerprint"])))
        if valid and status == "valid":
            expected = forecast["fill"]*(forecast["profit"]*payoff["win_r"]+(1-forecast["profit"])*payoff["loss_r"])
            valid = abs(expected-forecast["utility"]) < 1e-9 and abs(expected-payoff["expected_r"]) < 1e-9
        interval = [payoff[key] for key in ("lower_r", "upper_r", "interval_level")]
        if any(value is not None for value in interval):
            valid = (valid and all(value is not None for value in interval)
                     and interval[0] <= payoff["expected_r"] <= interval[1] and 0 < interval[2] < 1)
        payoff["status"] = "valid" if valid else "invalid"
        if not valid and status == "valid":
            status = "invalid_payoff_prediction"
    return {"forecast": forecast, "prediction_time_ms": predicted,
            "model_trained_at_ms": trained, "model_run_id": run_id,
            "feature_schema_hash": schema, "target_version": target, "payoff": payoff}, status


class FeedbackEngine:
    def __init__(self, store, learning_config=LEARNING, lifecycle=TRADE_LIFECYCLE,
                 tracker_config=PAPER_TRACKER, config=FEEDBACK, active_config=ACTIVE_LEARNING):
        self.store, self.learning, self.lifecycle = store, learning_config, lifecycle
        self.tracker, self.config = tracker_config, config
        self.ledger = FeedbackStore(store)
        self.sampler = ActivePaperSampler(learning_config, lifecycle, tracker_config, config, active_config)

    @staticmethod
    def _now(now_ms):
        return int(time.time()*1000) if now_ms is None else int(now_ms)

    def capture(self, *, scores, ta_by_symbol, registration, selected_symbols,
                exchange, now_ms=None):
        """Capture new accepted plans and deterministic bounded near-misses.

        No historical backfill: a snapshot that failed to commit before its
        outcome is never reconstructed later under a forward-evidence label.
        """
        if not self.config.enabled:
            return {"status": "disabled"}
        from learning.economic_learning import ECONOMIC_FEATURE_ORDER, score_features

        now = self._now(now_ms)
        counts = Counter()
        lookup = {str(s.symbol).upper(): s for s in scores.values()}
        ta_lookup = {str(key).upper(): value for key, value in ta_by_symbol.items()}
        selected_symbols = {str(symbol).upper() for symbol in selected_symbols}
        selected = [(lookup.get(str(item["symbol"]).upper()), item["paper_trade_id"])
                    for item in registration.get("new_setups", [])]
        rejected = [score for symbol, score in lookup.items() if symbol not in selected_symbols
                    and getattr(score, "feedback_eligible", False)
                    and getattr(score, "trade_plan", None) is not None
                    and getattr(score, "setup_rejection_reasons", None)]
        candidates = [(score, trade_id, "paper_forward") for score, trade_id in selected]
        captured_rejected = []
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            active_rejected = conn.execute("""SELECT COUNT(*) FROM feedback_predictions p
                JOIN feedback_progress s USING(prediction_id) WHERE p.strategy_version=?
                AND p.source='rejected_shadow' AND s.status='pending'""",
                (self.learning.strategy_version,)).fetchone()[0]
            budget = max(0, min(self.config.max_rejected_per_cycle,
                               self.config.max_capture_per_cycle-len(candidates),
                               self.config.max_active_rejected-active_rejected))
            if rejected and active_rejected >= self.config.max_active_rejected:
                counts["rejected_capacity"] += 1
            chosen, sampling, batch_key = self.sampler.prepare(
                conn, rejected, ta_lookup, exchange, now, budget, forecast_snapshot, counts)
            selected_meta = {item["symbol"]: item["selection"] for item in chosen}
            candidates += [(item["score"], None, "rejected_shadow") for item in chosen]
            for score, trade_id, source in candidates[:self.config.max_capture_per_cycle]:
                if score is None:
                    counts["missing_score"] += 1
                    continue
                ta = ta_lookup.get(str(score.symbol).upper())
                signal = finite(getattr(ta, "as_of_ms", None))
                interval = timeframe_to_milliseconds(self.tracker.timeframe)
                if signal is None or not 0 <= now-signal < interval:
                    counts["stale_or_future_signal"] += 1
                    continue
                if trade_id:
                    row = conn.execute("SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone()
                    if row is None:
                        counts["missing_paper_plan"] += 1
                        continue
                    raw = dict(row)
                    if raw.get("execution_model") == "bid-ask-single-entry-v1" or not raw.get("require_retest_confirmation"):
                        counts["separate_execution_model"] += 1
                        continue
                    if (raw["strategy_version"] != self.learning.strategy_version
                            or raw["policy_version"] != self.lifecycle.policy_version
                            or raw["signal_time_ms"] != int(signal)
                            or raw["fill_time_ms"] is not None or raw["exit_time_ms"] is not None):
                        counts["already_resolved_or_mismatched"] += 1
                        continue
                    plan = {key: raw[key] for key in ("paper_trade_id", "exchange", "symbol", "side",
                        "timeframe", "signal_time_ms", "tracking_horizon_bars", "planned_entry",
                        "entry_low", "entry_high", "stop_loss", "take_profit_1", "funding_rate",
                        "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms")}
                    policy = policy_snapshot(raw)
                else:
                    if active_rejected >= self.config.max_active_rejected:
                        counts["rejected_capacity"] += 1
                        continue
                    symbol = str(score.symbol).upper()
                    p = score.trade_plan
                    policy = policy_snapshot(self.lifecycle)
                    identity = [exchange, symbol, self.learning.strategy_version,
                                self.lifecycle.policy_version, p.side, int(signal)]
                    plan = {"paper_trade_id": "rejected-"+fingerprint(identity), "exchange": exchange,
                        "symbol": symbol, "side": p.side, "timeframe": self.tracker.timeframe,
                        "signal_time_ms": int(signal), "tracking_horizon_bars": self.tracker.horizon_bars,
                        "planned_entry": finite(getattr(p, "entry", None)),
                        **{key: finite(getattr(p, key, None)) for key in
                           ("entry_low", "entry_high", "stop_loss", "take_profit_1")},
                        **{key: finite(getattr(score, key, None)) for key in
                           ("funding_rate", "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms")}}
                    existing = conn.execute("""SELECT 1 FROM feedback_predictions p
                        JOIN feedback_progress s USING(prediction_id) WHERE p.strategy_version=?
                        AND p.policy_version=? AND p.source='rejected_shadow' AND p.exchange=?
                        AND p.symbol=? AND p.side=? AND (s.status='pending' OR p.horizon_end_ms>?) LIMIT 1""",
                        (self.learning.strategy_version, self.lifecycle.policy_version, exchange,
                         symbol, p.side, int(signal))).fetchone()
                    if existing:
                        counts["overlapping_rejected_setup"] += 1
                        continue
                prices = [finite(plan[key]) for key in ("planned_entry", "entry_low", "entry_high", "stop_loss", "take_profit_1")]
                if (any(value is None or value <= 0 for value in prices)
                    or not 1 <= plan["tracking_horizon_bars"] <= 512
                    or plan["side"] not in {"LONG", "SHORT"}
                    or not prices[1] <= prices[0] <= prices[2]
                    or not (prices[3] < prices[0] < prices[4] if plan["side"] == "LONG" else prices[4] < prices[0] < prices[3])):
                    counts["invalid_geometry"] += 1
                    continue
                # Recheck after obtaining SQLite's write lock and preparing the
                # plan: a lock wait must not backdate a late snapshot.
                now = self._now(now_ms)
                if not 0 <= now-signal < interval:
                    counts["stale_or_future_signal"] += 1
                    continue
                if source == "rejected_shadow":
                    # Match WAVE: a candle already open at the decision cannot
                    # establish a post-decision touch. Still count it for expiry.
                    plan.update(strategy_type="WAVE", fill_eligible_at_ms=now)
                forecast, forecast_status = forecast_snapshot(score, now, signal)
                regime = classify_regime(getattr(score, "ml_features", {}), side=plan["side"])
                snapshot = {**forecast, "plan": plan, "policy": policy,
                    "active_learning": selected_meta.get(str(score.symbol).upper()) if source == "rejected_shadow" else None,
                    "feature_snapshot_schema_hash": feature_hash(ECONOMIC_FEATURE_ORDER),
                    "learning_target_version": ECONOMIC_LEARNING.target_version,
                    "regime": regime.combined_regime, "regime_version": regime.regime_version,
                    "features": {key: finite(value) for key, value in score_features(score).items()},
                    "rejection_reasons": list(getattr(score, "setup_rejection_reasons", []) or []),
                    "cost": {"fee_bps_per_side": self.learning.fee_bps_per_side,
                             "slippage_bps_per_side": self.learning.slippage_bps_per_side,
                             "funding_bps_per_8h": self.learning.funding_bps_per_8h}}
                prediction = {"prediction_id": plan["paper_trade_id"],
                    "strategy_version": self.learning.strategy_version, "policy_version": self.lifecycle.policy_version,
                    "source": source, "paper_trade_id": trade_id, "exchange": exchange,
                    "symbol": plan["symbol"], "side": plan["side"], "signal_time_ms": int(signal),
                    "recorded_at_ms": now, "horizon_end_ms": int(signal)+plan["tracking_horizon_bars"]*interval,
                    "model_run_id": forecast["model_run_id"], "forecast_status": forecast_status,
                    "snapshot_json": encode(snapshot)}
                inserted = self.ledger.insert_prediction(conn, prediction)
                counts[source if inserted else "duplicate"] += 1
                active_rejected += int(inserted and source == "rejected_shadow")
                if inserted and source == "rejected_shadow":
                    captured_rejected.append(prediction["prediction_id"])
                    counts["selected_"+snapshot["active_learning"]["lane"]] += 1
            sampling.update(captured=len(captured_rejected), captured_prediction_ids=captured_rejected)
            if batch_key is not None:
                conn.execute("INSERT INTO feedback_selection_batches VALUES (?,?,?,?,?,?,?)",
                             (sampling["batch_id"], *batch_key, now, encode(sampling)))
        counts["capture_limit"] = self.config.max_capture_per_cycle
        self.store.set_metadata(f"feedback_capture_latest:{self.learning.strategy_version}:{self.lifecycle.policy_version}",
                                encode({**dict(counts), "generated_at_ms": now, "active_learning": sampling}))
        return dict(counts)

    def _observation(self, prediction, now):
        snapshot = json.loads(prediction["snapshot_json"])
        plan = snapshot["plan"]
        interval = timeframe_to_milliseconds(plan["timeframe"])
        if prediction["source"] == "paper_forward":
            with self.store._connect() as conn:
                raw = conn.execute("SELECT status,fill_time_ms,exit_time_ms,net_r FROM paper_trades WHERE paper_trade_id=?",
                                   (prediction["paper_trade_id"],)).fetchone()
            if raw is None:
                return {}, "missing_paper_trade"
            return {"plan_status": raw["status"], "fill_time_ms": raw["fill_time_ms"],
                    "available_at_ms": raw["exit_time_ms"]+interval if raw["exit_time_ms"] is not None else None,
                    "net_r": finite(raw["net_r"])}, "paper_tracker_observation"
        if (plan.get("strategy_type") != "WAVE"
                or plan.get("fill_eligible_at_ms") != prediction["recorded_at_ms"]):
            raise ValueError("Missing or incompatible rejected-plan decision clock")
        bars = load_paths(self.store, [plan], now)[plan["paper_trade_id"]]
        future, expected = closed_bar_prefix(bars, plan["signal_time_ms"], interval, plan["tracking_horizon_bars"], now)
        result = simulate_retest_plan({**plan, "entry_price": plan["planned_entry"]}, future,
            interval_ms=interval, policy=SimpleNamespace(**snapshot["policy"]),
            observation_complete=len(future) == plan["tracking_horizon_bars"])
        if len(future) < expected and result["plan_status"] not in FILLED_STATUSES | NO_FILL_STATUSES:
            result["plan_status"] = "DATA_GAP"
        result["available_at_ms"] = result["outcome_time_ms"]+interval if result.get("outcome_time_ms") is not None else None
        if result["plan_status"] in FILLED_STATUSES:
            entry = result["actual_entry_price"]
            risk_pct = abs(entry-plan["stop_loss"])/entry*100.0
            hours = max(0.0, (result["available_at_ms"]-result["fill_time_ms"])/3_600_000.0)
            cost = CostModel(**snapshot["cost"]).round_trip_cost_pct(hours, side=plan["side"],
                **{key: plan.get(key) for key in ("funding_rate", "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms")},
                entry_time_ms=result["fill_time_ms"], exit_time_ms=result["available_at_ms"])
            result["net_r"] = result["plan_r_multiple"] - cost/risk_pct
        return result, "rejected_ohlcv_counterfactual"

    def resolve(self, *, now_ms=None):
        if not self.config.enabled:
            return {"status": "disabled"}
        now = self._now(now_ms)
        started = time.monotonic()
        deadline = started+self.config.max_runtime_seconds
        counts = Counter()
        # Reserve capacity for each source so a rejected backlog cannot starve
        # observed paper labels. The combined query and replay work stays bounded.
        rejected_limit = min(self.config.rejected_resolve_batch, self.config.resolve_batch_size // 2)
        due = self.ledger.due(self.learning.strategy_version, self.lifecycle.policy_version,
                             now, self.config.resolve_batch_size-rejected_limit, "paper_forward")
        due += self.ledger.due(self.learning.strategy_version, self.lifecycle.policy_version,
                              now, rejected_limit, "rejected_shadow")
        for prediction in due:
            if time.monotonic() >= deadline:
                counts["time_budget_exhausted"] = 1
                break
            if prediction["source"] == "rejected_shadow":
                counts["rejected_inspected"] += 1
            try:
                result, provenance = self._observation(prediction, now)
            except (ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
                self.ledger.record_result(prediction, [], "quarantined",
                    "invalid_observation:"+type(exc).__name__, now, now)
                counts["quarantined"] += 1
                counts["inspected"] += 1
                continue
            labels = []
            status, reason = "pending", result.get("plan_status", provenance)
            fill = finite(result.get("fill_time_ms"))
            terminal = result.get("plan_status") in FILLED_STATUSES | NO_FILL_STATUSES
            available = finite(result.get("available_at_ms"))
            if fill is not None and fill <= now:
                if fill < prediction["recorded_at_ms"]:
                    status, reason = "quarantined", "outcome_precedes_capture"
                else:
                    labels.append(("fill", 1.0, int(fill), provenance))
            if terminal and available is not None and available <= now and status != "quarantined":
                if available < prediction["recorded_at_ms"]:
                    status, reason = "quarantined", "outcome_precedes_capture"
                elif result["plan_status"] in NO_FILL_STATUSES and fill is None:
                    labels += [("fill", 0.0, int(available), provenance), ("utility", 0.0, int(available), provenance)]
                    status = "complete"
                elif (result["plan_status"] in FILLED_STATUSES and fill is not None
                      and fill <= available and finite(result.get("net_r")) is not None):
                    net = result["net_r"]
                    labels += [("profit", float(net > 0), int(available), provenance), ("utility", net, int(available), provenance)]
                    status = "complete"
            if status == "pending" and now > prediction["horizon_end_ms"]+self.config.gap_grace_hours*3_600_000:
                status, reason = "quarantined", "unresolved_after_grace"
            counts["new_labels"] += self.ledger.record_result(prediction, labels, status, reason, now,
                                                             now+self.config.min_poll_seconds*1000)
            counts[status] += 1
            counts["inspected"] += 1
        learner = self.ledger.consume(self.learning.strategy_version, self.config.stats_batch_size,
                                      deadline=deadline, clock=time.monotonic)
        report = {**dict(counts), **learner, "generated_at_ms": now,
                  "policy_version": self.lifecycle.policy_version,
                  "elapsed_seconds": time.monotonic()-started,
                  "batch_limit": self.config.resolve_batch_size,
                  "safety": "diagnostic_feedback_no_model_or_capital_change"}
        self.store.set_metadata(f"feedback_worker_latest:{self.learning.strategy_version}", encode(report))
        return report

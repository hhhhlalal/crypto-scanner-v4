"""Prospective champion/challenger evaluation in an isolated shadow registry.

Promotion changes the primary shadow policy only. Scanner signals, policy
configuration, paper allocations and existing positions never read this pointer.
"""
from __future__ import annotations

import json
import math
import statistics
import time
from collections import defaultdict
from types import SimpleNamespace

from config import (EXECUTION_LAB, LEARNING, POLICY_GOVERNANCE,
                    REGIME_EVALUATION, TRADE_LIFECYCLE)
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.replay import (
    ExecutionScenario, finite, fingerprint, funding_lookup_for, load_paths, replay_execution,
)
from learning.governance.policy_registry import PolicyRegistry, encode, registry_key
from learning.governance.kernel import gated_transition
from learning.regime import classify_regime

DAY_MS = 86_400_000


def evidence(pairs, state, now):
    """Compare paired utilities with shared signal-time clusters and regimes."""
    gates = json.loads(state["gates_json"])
    relevant = [p for p in pairs if p["mature_at_ms"] <= now and
                (state["phase"] != "canary" or p["assigned_id"] == p["candidate_id"])]
    matched = []
    for pair in relevant:
        if pair["status"] != "terminal":
            continue
        base, candidate = json.loads(pair["baseline_json"]), json.loads(pair["candidate_json"])
        if (not base.get("terminal") or not candidate.get("terminal")
                or finite(base.get("utility_r")) is None or finite(candidate.get("utility_r")) is None):
            continue
        matched.append({**pair, "base": base, "candidate": candidate,
                        "delta": candidate["utility_r"] - base["utility_r"]})
    matched.sort(key=lambda row: (row["signal_time_ms"], row["paper_trade_id"]))
    buckets, regimes = defaultdict(list), defaultdict(list)
    for row in matched:
        buckets[row["signal_time_ms"]].append(row)
        if row["regime"] != "UNKNOWN":
            regimes[row["regime"]].append(row)
    cluster_delta = [statistics.mean(r["delta"] for r in group) for group in buckets.values()]
    curve = peak = drawdown = 0.0
    for group in buckets.values():
        curve += statistics.mean(r["candidate"]["utility_r"] for r in group)
        peak = max(peak, curve)
        drawdown = min(drawdown, curve - peak)
    avg_delta = statistics.mean(cluster_delta) if cluster_delta else None
    # Descriptive conservative dispersion gate, not an independence claim or
    # a repeatedly-valid statistical confidence interval.
    lower = (avg_delta - 2.5 * statistics.stdev(cluster_delta) / math.sqrt(len(cluster_delta))
             if len(cluster_delta) > 1 else None)
    times = sorted(buckets)
    span = (times[-1] - times[0]) / DAY_MS if times else 0.0
    filled = sum(bool(row["candidate"]["filled"]) for row in matched)
    known = sum(len(rows) for rows in regimes.values())
    by_regime = {name: {"pairs": len(rows), "delta_utility_r": statistics.mean(r["delta"] for r in rows)}
                 for name, rows in regimes.items()}
    supported = [r for r in by_regime.values() if r["pairs"] >= gates["min_regime_pairs"]]
    minimum = gates["min_shadow_pairs"] if state["phase"] == "shadow" else gates["min_canary_pairs"]
    latest_result = max((max(r["base"].get("outcome_time_ms") or r["signal_time_ms"],
                            r["candidate"].get("outcome_time_ms") or r["signal_time_ms"])
                         for r in matched), default=None)
    checks = {
        "matched_sample": len(matched) >= minimum,
        "filled_sample": filled >= gates["min_filled"],
        "independent_signal_times": len(buckets) >= gates["min_signal_times"],
        "observation_span": span >= gates["min_days"],
        "coverage": bool(relevant) and len(matched) / len(relevant) >= gates["min_coverage"],
        "no_mature_backlog": not any(p["status"] == "pending" for p in relevant),
        "positive_candidate_utility": bool(matched) and statistics.mean(r["candidate"]["utility_r"] for r in matched) > 0,
        "utility_improvement": avg_delta is not None and avg_delta >= gates["min_utility_lift_r"],
        "dispersion_buffer": lower is not None and lower > 0,
        "drawdown": drawdown >= -gates["max_drawdown_r"],
        "regime_coverage": bool(matched) and known / len(matched) >= gates["min_regime_coverage"],
        "regime_robustness": bool(supported) and all(r["delta_utility_r"] >= -gates["max_regime_degradation_r"] for r in supported),
        "freshness": latest_result is not None and now - latest_result <= gates["max_stale_days"] * DAY_MS,
    }
    recent = matched[-int(gates["rollback_window"]):]
    recent_delta = statistics.mean(r["delta"] for r in recent) if recent else None
    reason = None
    if state["phase"] in {"canary", "monitoring"}:
        if drawdown < -gates["max_drawdown_r"]:
            reason = "drawdown_limit"
        elif len(recent) >= gates["rollback_min_pairs"] and recent_delta < -gates["rollback_degradation_r"]:
            reason = "paired_utility_degradation"
        elif (len(relevant) >= gates["rollback_min_pairs"]
              and sum(p["status"] == "quarantined" for p in relevant) / len(relevant) > 0.20):
            reason = "execution_data_quality"
        elif now - max(latest_result or 0, state["phase_started_at_ms"]) > gates["max_stale_days"] * DAY_MS:
            reason = "stale_forward_evidence"
    return {"matched_pairs": len(matched), "mature_pairs": len(relevant),
            "filled": filled, "signal_times": len(buckets), "span_days": span,
            "coverage": len(matched)/len(relevant) if relevant else 0.0,
            "delta_utility_r": avg_delta, "dispersion_buffer_r": lower,
            "max_drawdown_r": drawdown, "by_regime": by_regime,
            "gates": checks, "promotion_eligible": all(checks.values()),
            "rollback_reason": reason, "evidence_source": "prospective_paper_execution_proxy"}


class PolicyGovernance:
    def __init__(self, store, learning_config=LEARNING, lifecycle=TRADE_LIFECYCLE,
                 config=POLICY_GOVERNANCE, execution_config=EXECUTION_LAB,
                 regime_config=REGIME_EVALUATION):
        self.store, self.learning, self.lifecycle = store, learning_config, lifecycle
        self.config, self.execution_config, self.regime_config = config, execution_config, regime_config
        self.registry = PolicyRegistry(store, learning_config.strategy_version, lifecycle)

    @staticmethod
    def _now(now_ms):
        return int(time.time() * 1000) if now_ms is None else int(now_ms)

    def _ensure(self, now):
        if not self.config.enabled:
            raise ValueError("Policy governance is disabled")
        scenario = ExecutionScenario(notional_usdt=self.execution_config.requested_notional_usdt,
            max_snapshot_age_ms=self.execution_config.max_snapshot_age_ms,
            fee_bps_per_side=self.learning.fee_bps_per_side,
            slippage_bps=self.learning.slippage_bps_per_side,
            funding_bps_per_8h=self.learning.funding_bps_per_8h)
        return self.registry.ensure(self.lifecycle, scenario, self.config, self.regime_config, now)

    def _pairs(self, conn, state):
        return [dict(row) for row in conn.execute("""SELECT * FROM shadow_policy_pairs
            WHERE strategy=? AND epoch=? ORDER BY signal_time_ms DESC, paper_trade_id DESC LIMIT 5000""",
            (self.registry.key, state["epoch"])).fetchall()]

    def _evidence(self, conn, state, now):
        stats = evidence(self._pairs(conn, state), state, now)
        unseen = conn.execute("""SELECT 1 FROM paper_trades t
            WHERE t.strategy_version=? AND t.policy_version=? AND t.signal_time_ms>=?
              AND t.created_at_ms>=? AND t.created_at_ms<=? AND t.signal_time_ms<=?
              AND NOT EXISTS (SELECT 1 FROM shadow_policy_pairs p WHERE p.strategy=?
                AND p.epoch=? AND p.paper_trade_id=t.paper_trade_id) LIMIT 1""",
            (self.registry.strategy, state["source_policy_version"], state["phase_started_at_ms"],
             state["phase_started_at_ms"], now, now, self.registry.key, state["epoch"])).fetchone()
        pending = conn.execute("""SELECT 1 FROM shadow_policy_pairs WHERE strategy=?
            AND epoch=? AND status='pending' AND mature_at_ms<=? LIMIT 1""",
            (self.registry.key, state["epoch"], now)).fetchone()
        stats["gates"]["enrollment_caught_up"] = unseen is None
        stats["gates"]["no_mature_backlog"] = pending is None
        stats["promotion_eligible"] = all(stats["gates"].values())
        return stats

    def status(self, *, now_ms=None):
        now = self._now(now_ms)
        with self.store._connect() as conn:
            state = self.registry.state(conn)
            events = [dict(row) for row in conn.execute("""SELECT event_id,event_type,event_time_ms,epoch,details_json
                FROM shadow_policy_events WHERE strategy=? ORDER BY event_id DESC LIMIT 10""",
                (self.registry.key,)).fetchall()]
            stats = self._evidence(conn, state, now) if state else None
        return {"report_version": "policy-governance-v2", "generated_at_ms": now,
                "strategy_version": self.registry.strategy, "registry_key": self.registry.key,
                "source_policy_version": self.lifecycle.policy_version,
                "status": state["phase"] if state else "not_initialized",
                "scope": "shadow_registry_only_no_paper_capital_effect", "auto_promote": False,
                "state": state, "evidence": stats, "events": events, "max_evidence_rows": 5000}

    def _publish(self, now):
        report = self.status(now_ms=now)
        self.store.set_metadata(f"policy_governance_latest:{self.registry.key}", encode(report))
        return report

    def register(self, name, policy, *, now_ms=None):
        now = self._now(now_ms)
        self._ensure(now)
        self.registry.register(name, policy, now)
        return self._publish(now)

    def _enroll(self, now):
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self.registry.state(conn)
            if state["phase"] == "idle":
                return state
            base_id = state["previous_id"] if state["phase"] == "monitoring" else state["champion_id"]
            candidate_id = state["champion_id"] if state["phase"] == "monitoring" else state["challenger_id"]
            gates = json.loads(state["gates_json"])
            rows = conn.execute("""SELECT t.* FROM paper_trades t
                WHERE t.strategy_version=? AND t.policy_version=?
                  AND t.signal_time_ms>=? AND t.created_at_ms>=? AND t.created_at_ms<=?
                  AND t.signal_time_ms<=? AND NOT EXISTS (
                    SELECT 1 FROM shadow_policy_pairs p WHERE p.strategy=? AND p.epoch=?
                      AND p.paper_trade_id=t.paper_trade_id)
                ORDER BY t.signal_time_ms,t.paper_trade_id LIMIT ?""",
                (self.registry.strategy, state["source_policy_version"], state["phase_started_at_ms"],
                 state["phase_started_at_ms"], now, now, self.registry.key, state["epoch"],
                 self.config.max_plans_per_run)).fetchall()
            for raw in rows:
                plan = dict(raw)
                interval = timeframe_to_milliseconds(plan["timeframe"])
                regime = classify_regime(plan["feature_json"], side=plan["side"],
                    config=SimpleNamespace(**json.loads(state["regime_json"])))
                bucket = int(fingerprint([candidate_id, plan["paper_trade_id"]]), 16) % 100
                assigned = (candidate_id if state["phase"] == "monitoring" or
                            (state["phase"] == "canary" and bucket < gates["canary_percent"]) else base_id)
                conn.execute("""INSERT OR IGNORE INTO shadow_policy_pairs
                    (strategy,epoch,paper_trade_id,baseline_id,candidate_id,assigned_id,
                     signal_time_ms,mature_at_ms,plan_json,regime) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (self.registry.key, state["epoch"], plan["paper_trade_id"], base_id, candidate_id,
                     assigned, plan["signal_time_ms"],
                     plan["signal_time_ms"] + plan["tracking_horizon_bars"] * interval,
                     encode(plan), regime.combined_regime if regime.regime_quality == "COMPLETE" else "UNKNOWN"))
            return state

    def run(self, *, now_ms=None):
        now = self._now(now_ms)
        if not self.config.enabled:
            return {"status": "disabled", "scope": "shadow_registry_only"}
        self._ensure(now)
        state = self._enroll(now)
        if state["phase"] == "idle":
            return self._publish(now)
        try:
            with self.store._connect() as conn:
                rows = [dict(row) for row in conn.execute("""SELECT * FROM shadow_policy_pairs
                    WHERE strategy=? AND epoch=? AND status='pending' AND mature_at_ms<=?
                    ORDER BY signal_time_ms,paper_trade_id LIMIT ?""",
                    (self.registry.key, state["epoch"], now, self.config.max_plans_per_run)).fetchall()]
                ids = {value for value in (state["champion_id"], state["challenger_id"], state["previous_id"]) if value}
                policies = {key: self.registry.policy(conn, key) for key in ids}
        except (ValueError, KeyError, TypeError):
            if state["phase"] not in {"canary", "monitoring"}:
                raise
            # A concurrent operator transition wins over this stale worker.
            with self.store._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                current = self.registry.state(conn)
                if current["epoch"] == state["epoch"]:
                    self.registry.rollback(conn, current, now, "artifact_integrity_error")
            return self._publish(now)
        plans = [json.loads(row["plan_json"]) for row in rows]
        paths = load_paths(self.store, plans, now)
        funding_lookup = funding_lookup_for(self.store)
        outputs = []
        for pair, plan in zip(rows, plans):
            results = []
            for key in ("baseline_id", "candidate_id"):
                artifact = policies[pair[key]]
                results.append(replay_execution(plan, paths[plan["paper_trade_id"]],
                    artifact["policy"], ExecutionScenario(**artifact["scenario"]), now_ms=now,
                    funding_lookup=funding_lookup))
            outputs.append((pair, results))
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self.registry.state(conn)
            if current["epoch"] == state["epoch"]:
                for pair, results in outputs:
                    status = "terminal" if all(r["terminal"] for r in results) else "quarantined"
                    conn.execute("""UPDATE shadow_policy_pairs SET status=?,baseline_json=?,candidate_json=?,evaluated_at_ms=?
                        WHERE strategy=? AND epoch=? AND paper_trade_id=? AND status='pending'""",
                        (status, encode(results[0]), encode(results[1]), now, self.registry.key,
                         state["epoch"], pair["paper_trade_id"]))
                stats = self._evidence(conn, state, now)
                if stats["rollback_reason"]:
                    self.registry.rollback(conn, state, now, stats["rollback_reason"])
        return self._publish(now)

    def promote(self, stage, *, now_ms=None):
        now = self._now(now_ms)
        self._ensure(now)
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self.registry.state(conn)
            required = {"canary": "shadow", "champion": "canary", "complete": "monitoring"}
            if stage not in required or state["phase"] != required[stage]:
                raise ValueError("Invalid promotion stage")
            # Never trust a cached report or caller-supplied performance.
            def require_eligible(stats):
                if not stats["promotion_eligible"]:
                    failed = [key for key, passed in stats["gates"].items() if not passed]
                    raise ValueError("Promotion blocked: " + ", ".join(failed))

            def validate_artifacts():
                self.registry.policy(conn, state["champion_id"])
                if state["challenger_id"]:
                    self.registry.policy(conn, state["challenger_id"])

            def publish(stats):
                if stage == "canary":
                    values = ("canary", state["champion_id"], state["challenger_id"], None)
                elif stage == "champion":
                    values = ("monitoring", state["challenger_id"], None, state["champion_id"])
                else:
                    values = ("idle", state["champion_id"], None, None)
                return self.registry.change(conn, state, *values, now, "promoted_" + stage, stats)

            gated_transition(evaluate=lambda: self._evidence(conn, state, now),
                             require_eligible=require_eligible,
                             validate_artifacts=validate_artifacts, publish=publish)
        return self._publish(now)

    def rollback(self, reason, *, now_ms=None):
        now = self._now(now_ms)
        if not str(reason).strip():
            raise ValueError("Rollback reason is required")
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self.registry.state(conn)
            if state:
                self.registry.rollback(conn, state, now, str(reason))
        return self._publish(now)


def load_latest_policy_governance(store, strategy_version, lifecycle=TRADE_LIFECYCLE):
    try:
        key = registry_key(strategy_version, lifecycle)
        value = json.loads(store.get_metadata(f"policy_governance_latest:{key}") or "null")
    except (ValueError, TypeError):
        return None
    if (isinstance(value, dict) and value.get("registry_key") == key
            and value.get("strategy_version") == strategy_version
            and value.get("source_policy_version") == lifecycle.policy_version):
        return value
    return None

"""Choose useful shadow observations and admit bounded proxies to train only.

Selection reads signal-time forecasts and prior capture counts, never PnL.
Hash exploration is reproducible, not an unbiased randomized control trial.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import asdict

import numpy as np
import pandas as pd

from config import ACTIVE_LEARNING, ECONOMIC_LEARNING
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.replay import finite
from learning.governance.policy_registry import encode
from learning.regime import classify_regime

# v1 counterfactuals could use an overlapping candle. Keep their immutable
# journals for diagnostics, but do not mix them into new training samples.
SELECTOR_VERSION = "active-paper-v2-clocked"


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()[:24]


def feature_hash(order):
    return hashlib.sha256("|".join(order).encode()).hexdigest()[:16]


def select_diverse(items, coverage, limit, exploration_slots=1, *, enabled=True):
    """Pure, bounded selection with one hash-exploration lane and soft diversity."""
    remaining = sorted(items, key=lambda x: x["tie"])
    chosen, groups, symbols = [], Counter(), set()
    while remaining and len(chosen) < limit:
        explore = not enabled or len(chosen) < min(exploration_slots, limit)
        candidates = []
        for item in remaining:
            if item["base"] in symbols:
                continue
            group = item["group"]
            novelty = 0.0 if "UNKNOWN" in group else 1/math.sqrt(1+coverage.get(group, 0))
            priority = (.7*item["uncertainty"]+.3*novelty)/(1+2*groups[group])
            candidates.append((item, novelty, priority))
        if not candidates:
            break
        item, novelty, priority = min(candidates, key=lambda x: (0 if explore else -x[2], x[0]["tie"]))
        chosen.append({**item, "lane": "exploration" if explore else "priority",
                       "coverage_score": novelty, "priority": priority,
                       "prior_group_captures": coverage.get(item["group"], 0)})
        groups[item["group"]] += 1
        symbols.add(item["base"])
        remaining = [x for x in remaining if x["tie"] != item["tie"]]
    return chosen


class ActivePaperSampler:
    def __init__(self, learning, lifecycle, tracker, feedback, config=ACTIVE_LEARNING):
        config.validate()
        self.learning, self.lifecycle, self.tracker, self.feedback = learning, lifecycle, tracker, feedback
        self.config = config

    def prepare(self, conn, scores, ta_lookup, exchange, now, budget, forecast_fn, counts):
        from learning.economic_learning import ECONOMIC_FEATURE_ORDER

        if budget <= 0 or not scores:
            return [], {"selector_version": SELECTOR_VERSION if self.config.enabled else "hash-fallback-v1",
                        "offered_candidates": len(scores), "inspected_candidates": 0,
                        "eligible_candidates": 0, "budget": budget, "reason": "no_capacity_or_candidates"}, None
        schema = feature_hash(ECONOMIC_FEATURE_ORDER)
        interval = timeframe_to_milliseconds(self.tracker.timeframe)
        ordered = sorted(scores, key=lambda s: digest([str(s.symbol).upper(),
                         getattr(ta_lookup.get(str(s.symbol).upper()), "as_of_ms", None)]))
        items = []
        for score in ordered[:self.config.max_candidates]:
            symbol = str(score.symbol).upper()
            signal = finite(getattr(ta_lookup.get(symbol), "as_of_ms", None))
            if signal is None or not 0 <= now-signal < interval:
                counts["stale_or_future_signal"] += 1
                continue
            p = score.trade_plan
            prices = [finite(getattr(p, key, None)) for key in
                      ("entry", "entry_low", "entry_high", "stop_loss", "take_profit_1")]
            side = getattr(p, "side", None)
            if (any(v is None or v <= 0 for v in prices) or side not in {"LONG", "SHORT"}
                    or not 1 <= self.tracker.horizon_bars <= 512
                    or not prices[1] <= prices[0] <= prices[2]
                    or not (prices[3] < prices[0] < prices[4] if side == "LONG" else prices[4] < prices[0] < prices[3])):
                counts["invalid_geometry"] += 1
                continue
            # Exact indexed lookup; at most max_candidates probes. This avoids
            # spending the small observation budget on already tracked plans.
            exists = conn.execute("""SELECT 1 FROM feedback_predictions p JOIN feedback_progress s USING(prediction_id)
                WHERE p.strategy_version=? AND p.policy_version=? AND p.source='rejected_shadow'
                AND p.exchange=? AND p.symbol=? AND p.side=?
                AND (s.status='pending' OR p.horizon_end_ms>?) LIMIT 1""",
                (self.learning.strategy_version, self.lifecycle.policy_version, exchange, symbol, side, int(signal))).fetchone()
            if exists:
                counts["overlapping_rejected_setup"] += 1
                continue
            forecast, status = forecast_fn(score, now, signal)
            usable = (status == "valid" and forecast["feature_schema_hash"] == schema
                      and forecast["target_version"] == ECONOMIC_LEARNING.target_version)
            pf, pp = (forecast["forecast"][k] for k in ("fill", "profit"))
            uncertainty = (4*pf*(1-pf)+pf*4*pp*(1-pp))/2 if usable else 0.0
            regime = classify_regime(getattr(score, "ml_features", {}), side=side)
            group = f"{regime.regime_version}:{regime.combined_regime}:{side}"
            items.append({"score": score, "symbol": symbol, "base": symbol.split('/')[0],
                          "signal": int(signal), "group": group, "uncertainty": uncertainty,
                          "forecast_usable": usable, "tie": digest([symbol, side, int(signal)])})
        summary = {"selector_version": SELECTOR_VERSION if self.config.enabled else "hash-fallback-v1",
                   "config_fingerprint": digest(asdict(self.config)), "offered_candidates": len(scores),
                   "inspected_candidates": min(len(scores), self.config.max_candidates),
                   "eligible_candidates": len(items), "budget": budget,
                   "selection_biased": True, "selection_probability": None, "safety": "rejected_shadow_only"}
        if not items or budget <= 0:
            return [], summary, None
        anchor = int(now)//interval*interval
        # One budget per exchange/strategy/policy/bar, shared across processes
        # and configuration changes. Parent capture holds BEGIN IMMEDIATE.
        key = (self.learning.strategy_version, self.lifecycle.policy_version, exchange, anchor)
        if conn.execute("""SELECT 1 FROM feedback_selection_batches WHERE strategy_version=?
            AND policy_version=? AND exchange=? AND signal_time_ms=?""", key).fetchone():
            counts["selection_batch_already_recorded"] += 1
            return [], {**summary, "reason": "batch_already_recorded"}, None
        batch_id = digest(key)
        coverage = Counter()
        for row in conn.execute("""SELECT snapshot_json FROM feedback_predictions
            WHERE strategy_version=? AND policy_version=? AND recorded_at_ms<=? AND signal_time_ms<?
            ORDER BY signal_time_ms DESC,prediction_id DESC LIMIT ?""",
            (key[0], key[1], now, min(i["signal"] for i in items), self.config.coverage_window)):
            try:
                snap = json.loads(row[0])
                coverage[f"{snap['regime_version']}:{snap['regime']}:{snap['plan']['side']}"] += 1
            except (KeyError, ValueError, TypeError):
                continue
        selected = select_diverse(items, coverage, budget, self.config.exploration_slots, enabled=self.config.enabled)
        summary.update(batch_id=batch_id, signal_time_ms=anchor, proposed=len(selected),
                       coverage_captures=sum(coverage.values()),
                       pool_fingerprint=digest(sorted(i["tie"] for i in items)))
        for rank, item in enumerate(selected, 1):
            item["selection"] = {**summary, "rank": rank,
                **{k: item[k] for k in ("lane", "uncertainty", "coverage_score", "priority", "prior_group_captures", "forecast_usable")}}
        return selected, summary, key


def augment_probability_training(store, base_train, base_frame, *, cutoff_ms, now_ms,
                                 strategy, policy, target, feature_order, config=ACTIVE_LEARNING):
    """Add only complete captured counterfactuals known BEFORE calibration.

The base frame fixes all splits and readiness gates. Proxy rows never enter
calibration, test, the payoff fit, drift evidence, or outcome-count triggers.
"""
    config.validate()
    limit = min(config.training_max_samples, int(len(base_train)*config.training_max_fraction))
    audit = {"selector_version": SELECTOR_VERSION, "enabled": config.enabled and config.training_enabled,
             "scope": "probability_heads_train_only", "base_train_samples": len(base_train),
             "added_samples": 0, "max_added_samples": limit, "sample_weight": config.sample_weight,
             "cutoff_ms": int(cutoff_ms), "excluded": {}, "source": "rejected_shadow",
             "calibration_and_holdout_unchanged": True, "promotion_evidence": False}
    if not audit["enabled"] or limit == 0:
        return base_train, audit
    train_start = int(base_train["event_time_ms"].min())
    train_end = int(base_train["event_time_ms"].max())
    audit.update(train_start_ms=train_start, train_end_ms=train_end)
    with store._connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_predictions'").fetchone():
            return base_train, audit
        rows = conn.execute("""WITH candidates AS (
            SELECT p.*,s.status FROM feedback_predictions p JOIN feedback_progress s USING(prediction_id)
            WHERE p.strategy_version=? AND p.policy_version=? AND p.source='rejected_shadow'
              AND p.signal_time_ms BETWEEN ? AND ?
              AND p.signal_time_ms<? AND p.recorded_at_ms<? AND p.recorded_at_ms<=?
            ORDER BY p.signal_time_ms DESC,p.prediction_id DESC LIMIT ?)
            SELECT p.*,l.target,l.value,l.available_at_ms,l.recorded_at_ms AS label_recorded,l.provenance
            FROM candidates p LEFT JOIN feedback_labels l USING(prediction_id)
            ORDER BY p.signal_time_ms DESC,p.prediction_id DESC""",
            (strategy, policy, train_start, train_end, cutoff_ms, cutoff_ms, now_ms, config.training_max_samples)).fetchall()
    grouped = {}
    for raw in rows:
        row = dict(raw)
        item = grouped.setdefault(row["prediction_id"], {**row, "labels": {}})
        if row["target"]:
            item["labels"][row["target"]] = {k: row[k] for k in ("value", "available_at_ms", "label_recorded", "provenance")}
    # A captured proxy must be a member of an immutable selection batch;
    # a newly added JSON tag alone cannot turn legacy replay into this source.
    batches, requested = {}, set()
    for row in grouped.values():
        try:
            row["snapshot"] = json.loads(row["snapshot_json"])
            requested.add((row["snapshot"].get("active_learning") or {}).get("batch_id"))
        except (ValueError, TypeError, AttributeError):
            row["snapshot"] = {}
    requested.discard(None)
    with store._connect() as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_selection_batches'").fetchone():
            ids = sorted(str(v) for v in requested)
            for offset in range(0, len(ids), 400):
                part = ids[offset:offset+400]
                query = "SELECT * FROM feedback_selection_batches WHERE batch_id IN ("+','.join('?' for _ in part)+") AND strategy_version=? AND policy_version=?"
                for batch in conn.execute(query, [*part, strategy, policy]):
                    batches[batch["batch_id"]] = dict(batch)
    from learning.sources.dataset_identity import setup_identity
    seen, legacy_seen, seen_basic = set(), set(), set()
    if {"symbol", "side", "event_time_ms"}.issubset(base_frame.columns):
        for item in base_frame.to_dict('records'):
            identity = setup_identity(item)
            seen_basic.add((identity[1], identity[3], identity[4]))
            if not identity[0] or not identity[2]:
                legacy_seen.add((identity[1], identity[3], identity[4]))
            else:
                seen.add(identity)
    excluded, records, ids = Counter(), [], []
    schema = feature_hash(feature_order)
    for row in grouped.values():
        try:
            snap, labels = row["snapshot"], row["labels"]
            selection = snap.get("active_learning") or {}
            batch = batches.get(selection.get("batch_id"))
            if (selection.get("selector_version") != SELECTOR_VERSION
                    or not selection.get("batch_id") or snap.get("feature_snapshot_schema_hash") != schema
                    or snap.get("learning_target_version") != target or not batch
                    or batch["exchange"] != row["exchange"]
                    or not row["recorded_at_ms"] <= batch["recorded_at_ms"] < cutoff_ms
                    or batch["recorded_at_ms"] > now_ms
                    or json.loads(batch["summary_json"]).get("selector_version") != SELECTOR_VERSION
                    or row["prediction_id"] not in json.loads(batch["summary_json"]).get("captured_prediction_ids", [])):
                excluded["missing_or_mismatched_capture_provenance"] += 1
                continue
            if (row["status"] != "complete" or not {"fill", "utility"}.issubset(labels)
                    or not row["signal_time_ms"] <= row["recorded_at_ms"] < row["horizon_end_ms"] < cutoff_ms
                    or row["horizon_end_ms"] > now_ms):
                excluded["incomplete_or_unmatured"] += 1
                continue
            if not all(l["provenance"] == "rejected_ohlcv_counterfactual" and finite(l["value"]) is not None
                       and row["recorded_at_ms"] <= l["available_at_ms"] <= l["label_recorded"] < cutoff_ms
                       and l["label_recorded"] <= now_ms for l in labels.values()):
                excluded["noncausal_or_wrong_label_source"] += 1
                continue
            fill, utility = labels["fill"]["value"], labels["utility"]["value"]
            if (fill not in (0, 1) or (fill == 0 and (utility != 0 or "profit" in labels))
                    or (fill == 1 and ("profit" not in labels or labels["profit"]["value"] != float(utility > 0)))
                    or labels["fill"]["available_at_ms"] > labels["utility"]["available_at_ms"]
                    or (fill and labels["profit"]["available_at_ms"] != labels["utility"]["available_at_ms"])):
                excluded["invalid_labels"] += 1
                continue
            features = {k: finite(snap["features"].get(k)) for k in feature_order}
            if any(v is None for v in features.values()):
                excluded["invalid_features"] += 1
                continue
            row['timeframe'] = (snap.get('plan') or {}).get('timeframe') or ''
            identity = setup_identity(row, time_field='signal_time_ms')
            basic = (identity[1], identity[3], identity[4])
            ambiguous = not identity[0] or not identity[2]
            if identity in seen or basic in legacy_seen or (ambiguous and basic in seen_basic):
                excluded["duplicate_setup"] += 1
                continue
            seen.add(identity)
            seen_basic.add(basic)
            if ambiguous:
                legacy_seen.add(basic)
            records.append({**features, "event_time_ms": row["signal_time_ms"],
                "outcome_time_ms": labels["utility"]["available_at_ms"],
                "label_available_at_ms": max(l["label_recorded"] for l in labels.values()),
                "exchange": row["exchange"], "timeframe": row["timeframe"],
                "symbol": row["symbol"], "side": row["side"], "plan_status": "SHADOW_COUNTERFACTUAL",
                "outcome_source": "rejected_shadow", "utility_provenance": "rejected_ohlcv_counterfactual",
                "fill_label": fill, "profit_label": float(utility > 0) if fill else np.nan,
                "realized_utility_r": utility, "fill_weight": config.sample_weight, "profit_weight": config.sample_weight})
            ids.append(row["prediction_id"])
            if len(records) >= limit:
                break
        except (KeyError, TypeError, ValueError, AttributeError):
            excluded["malformed_snapshot"] += 1
    audit.update(added_samples=len(records), inspected_predictions=len(grouped),
                 excluded=dict(excluded), evidence_fingerprint=digest(ids), prediction_ids=ids)
    if not records:
        return base_train, audit
    # Only these columns enter the head fits; keep nullable reporting columns
    # in the original frame to avoid dtype-dependent concatenation behavior.
    fit_columns = list(feature_order)+["fill_label", "profit_label", "fill_weight", "profit_weight"]
    augmented = pd.concat([base_train[fit_columns], pd.DataFrame(records)[fit_columns]], ignore_index=True)
    return augmented, audit

"""Small conditional payoff heads and separately calibrated prediction bands.

All fitting is offline. Outcomes remain unchanged; the ridge targets alone
are winsorized using training quantiles. Bands describe individual setup
returns, not confidence bounds on expected profit or trading guarantees.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

PAYOFF_VERSION = "conditional-payoff-ridge-v1"
PAYOFF_FEATURES = ["trend_score", "adx_1h", "bb_bandwidth_pctile_1h", "relative_volume",
    "setup_score", "side_long", "planned_rr1", "entry_distance_atr", "stop_distance_atr",
    "funding_cost_pct", "spread_bps_signal", "book_snapshot_available", "depth_log_ratio_signal"]


def seal(model):
    payload = {k: v for k, v in model.items() if k != "fingerprint"}
    raw = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return {**payload, "fingerprint": hashlib.sha256(raw.encode()).hexdigest()[:24]}


def validate(model):
    if model is None:  # Alpha.13 and older pairs remain readable.
        return
    if (not isinstance(model, dict) or model.get("version") != PAYOFF_VERSION
            or model.get("feature_order") != PAYOFF_FEATURES
            or model.get("mode") not in {"conditional_ridge", "constant_fallback"}
            or seal(model)["fingerprint"] != model.get("fingerprint")):
        raise ValueError("Incompatible or corrupt payoff metadata")
    for name, head in model.get("heads", {}).items():
        if name not in {"win", "loss"}:
            raise ValueError("Unknown payoff head")
        for key, size in (("center", len(PAYOFF_FEATURES)), ("scale", len(PAYOFF_FEATURES)),
                          ("coefficients", len(PAYOFF_FEATURES)+1)):
            array = np.asarray(head[key], dtype=float)
            if array.shape != (size,) or not np.isfinite(array).all():
                raise ValueError("Invalid payoff parameters")
        if (min(head["scale"]) <= 0 or not 0 <= head["shrinkage"] <= 1
                or not all(math.isfinite(head[key]) for key in ("prior", "lower", "upper"))
                or not head["lower"] <= head["prior"] <= head["upper"]
                or (name == "win" and head["lower"] < 0)
                or (name == "loss" and head["upper"] > 0)):
            raise ValueError("Invalid signed payoff bounds")
    if model["mode"] == "conditional_ridge" and set(model.get("heads", {})) != {"win", "loss"}:
        raise ValueError("Missing conditional payoff head")
    interval = model.get("interval") or {}
    if interval.get("status") == "calibrated":
        if (interval.get("source") != "paper_tracker_observation"
                or not 0 < interval["level"] < 1 or not math.isfinite(interval["radius_r"])
                or interval["radius_r"] < 0 or interval["samples"] < 1):
            raise ValueError("Invalid payoff interval")


def _impute_missing(values):
    """Ridge cần số hữu hạn: NaN (thiếu) thành 0; cờ book_snapshot_available
    nằm trong feature nên model vẫn phân biệt được. Inf vẫn là lỗi."""
    values = np.asarray(values, dtype=float)
    if np.isinf(values).any():
        raise ValueError("Non-finite signal-time payoff features")
    return np.nan_to_num(values, nan=0.0)


def _matrix(frame):
    return _impute_missing(frame[PAYOFF_FEATURES].to_numpy(dtype=float))


def fit_payoff(train, config):
    filled = train.loc[train["fill_label"] == 1]
    groups = {"win": filled.loc[filled["realized_utility_r"] > 0],
              "loss": filled.loc[filled["realized_utility_r"] <= 0]}
    model = {"version": PAYOFF_VERSION, "mode": "constant_fallback",
             "feature_order": PAYOFF_FEATURES, "heads": {}, "interval": {"status": "unavailable"},
             "training_counts": {k: len(v) for k, v in groups.items()},
             "training_sources": {str(k): int(v) for k, v in filled["outcome_source"].value_counts().items()},
             "train_last_signal_ms": int(train["event_time_ms"].max()),
             "reason": "disabled" if not config.payoff_enabled else "insufficient_signed_payoff_samples"}
    if not config.payoff_enabled or min(len(v) for v in groups.values()) < config.payoff_min_per_head:
        return seal(model)
    for name, group in groups.items():
        x, y = _matrix(group), group["realized_utility_r"].to_numpy(dtype=float)
        if not np.isfinite(y).all():
            raise ValueError("Non-finite payoff targets")
        # Robust training bounds never cap the evaluation labels or recorded PnL.
        lower = min(0.0, float(np.quantile(y, 0.01))) if name == "loss" else 0.0
        upper = max(0.0, float(np.quantile(y, 0.99))) if name == "win" else 0.0
        target = np.clip(y, lower, upper)
        prior = float(target.mean())
        center = np.median(x, axis=0)
        scale = np.std(x, axis=0)
        scale = np.where(scale > 1e-8, scale, 1.0)
        z = np.column_stack((np.ones(len(x)), np.clip((x-center)/scale, -5, 5)))
        penalty = np.diag([0.0]+[config.payoff_ridge_alpha]*len(PAYOFF_FEATURES))
        coef = np.linalg.solve(z.T@z + penalty, z.T@(target-prior))
        model["heads"][name] = {"center": center.tolist(), "scale": scale.tolist(),
            "coefficients": coef.tolist(), "prior": prior, "lower": lower, "upper": upper,
            "shrinkage": len(group)/(len(group)+config.payoff_prior_strength)}
    model.update(mode="conditional_ridge", reason="fitted_training_only")
    return seal(model)


def predict_payoffs(model, x, base_win, base_loss):
    x = np.asarray(x, dtype=float)
    if x.ndim != 2 or x.shape[1] != len(PAYOFF_FEATURES) or np.isinf(x).any():
        raise ValueError("Invalid payoff inference features")
    x = _impute_missing(x)
    if not math.isfinite(base_win) or not math.isfinite(base_loss) or base_win < 0 or base_loss > 0:
        raise ValueError("Invalid global payoff prior")
    if not model or model["mode"] != "conditional_ridge":
        return np.full(len(x), base_win), np.full(len(x), base_loss)
    output = []
    for name in ("win", "loss"):
        head = model["heads"][name]
        z = np.column_stack((np.ones(len(x)), np.clip((x-head["center"])/head["scale"], -5, 5)))
        estimate = head["prior"] + head["shrinkage"]*(z@head["coefficients"])
        output.append(np.clip(estimate, head["lower"], head["upper"]))
    return tuple(output)


def predictions(metadata, x, p_fill, p_profit):
    economics = metadata["training_economics"]
    base_win, base_loss = float(economics["average_win_r"]), float(economics["average_loss_r"])
    model = metadata.get("payoff")
    win, loss = predict_payoffs(model, x, base_win, base_loss)
    pf, pp = np.asarray(p_fill, dtype=float), np.asarray(p_profit, dtype=float)
    if (pf.shape != win.shape or pp.shape != win.shape or not np.isfinite(pf).all()
            or not np.isfinite(pp).all() or np.any((pf < 0)|(pf > 1)|(pp < 0)|(pp > 1))):
        raise ValueError("Invalid economic probabilities")
    expected = pf*(pp*win+(1-pp)*loss)
    baseline = pf*(pp*base_win+(1-pp)*base_loss)
    interval = (model or {}).get("interval") or {}
    radius = interval.get("radius_r") if interval.get("status") == "calibrated" else None
    return {"win_r": win, "loss_r": loss, "expected_r": expected, "baseline_r": baseline,
            "lower_r": expected-radius if radius is not None else None,
            "upper_r": expected+radius if radius is not None else None,
            "mode": model["mode"] if model else "legacy_global",
            "version": model["version"] if model else "global-payoff-v1",
            "fingerprint": model.get("fingerprint") if model else None,
            "interval_level": interval.get("level") if radius is not None else None}


def calibrate_interval(model, frame, expected, config):
    expected = np.asarray(expected, dtype=float)
    if len(expected) != len(frame) or not np.isfinite(expected).all():
        raise ValueError("Invalid interval predictions")
    eligible = ((frame["outcome_source"] == "paper_tracker")
                & (frame["utility_provenance"] == "paper_tracker_observation")).to_numpy()
    errors = np.abs(frame["realized_utility_r"].to_numpy(dtype=float)[eligible]-expected[eligible])
    errors = errors[np.isfinite(errors)]
    interval = {"status": "insufficient_paper_calibration", "source": "paper_tracker_observation",
                "samples": len(errors), "level": config.payoff_interval_level}
    if len(errors) >= config.payoff_min_interval_samples:
        rank = math.ceil((len(errors)+1)*config.payoff_interval_level)
        if rank <= len(errors):
            interval.update(status="calibrated", radius_r=float(np.sort(errors)[rank-1]),
                first_signal_ms=int(frame.loc[eligible, "event_time_ms"].min()),
                last_signal_ms=int(frame.loc[eligible, "event_time_ms"].max()),
                interpretation="empirical_prediction_band_not_expected_profit_confidence")
    return seal({**model, "interval": interval})


def evaluate_payoff(frame, pred):
    observed = frame["realized_utility_r"].to_numpy(dtype=float)
    filled = frame["fill_label"].to_numpy(dtype=int) == 1
    groups = {"win": filled & (observed > 0), "loss": filled & (observed <= 0)}
    bands = pred["lower_r"] is not None
    return {"version": pred["version"], "mode": pred["mode"], "samples": len(frame),
        "mae_r": float(np.mean(np.abs(pred["expected_r"]-observed))),
        "baseline_mae_r": float(np.mean(np.abs(pred["baseline_r"]-observed))),
        "bias_r": float(np.mean(pred["expected_r"]-observed)),
        "heads": {name: {"samples": int(mask.sum()),
            "mae_r": float(np.mean(np.abs(pred[name+"_r"][mask]-observed[mask]))) if mask.any() else None}
            for name, mask in groups.items()},
        "interval": {"status": "calibrated" if bands else "unavailable", "level": pred["interval_level"],
            "coverage": float(np.mean((observed >= pred["lower_r"]) & (observed <= pred["upper_r"]))) if bands else None,
            "mean_width_r": float(np.mean(pred["upper_r"]-pred["lower_r"])) if bands else None}}

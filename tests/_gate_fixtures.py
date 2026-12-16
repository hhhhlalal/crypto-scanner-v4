"""Synthetic trainer evidence that passes learning.decision_gate (portfolio-gate-v1)."""
from learning.governance.decision_gate import evidence_lock


def gate_metrics(*, positions=200, expectancy=0.12, low=0.03, compounded=4.0, share=1.0,
                 wf_positions=400, auc=0.56, drawdown=-8.0, portfolio_return=6.0,
                 active_days=60, coverage=1.0, registered=3, lock=True):
    """Metrics dict in the shape ``AdaptiveTrainer.train`` stores (v2 gate inputs)."""
    metrics = {
        "candidate": {
            "auc": auc,
            "brier": 0.20,
            "economic": {
                "metrics": {"trades": positions * 2, "average_net_return_pct": expectancy},
                "portfolio_metrics": {
                    "portfolio_metrics_version": 3,
                    "candidate_signals": positions * 2,
                    "accepted_positions": positions,
                    "skipped_by_capacity": positions,
                    "settlement_events": positions,
                    "active_days": active_days,
                    "calendar_days": active_days,
                    "cumulative_return_pct": portfolio_return,
                    "max_drawdown_pct": drawdown,
                    "daily_bootstrap": {"status": "ok", "interval_low_pct": low},
                },
            },
        },
        "walk_forward": {"stability": {"portfolio": {
            "registered_folds": registered,
            "scored_folds": registered,
            "fold_coverage": coverage,
            "profitable_share_registered": share,
            "total_positions": wf_positions,
            "compounded_return_pct": compounded,
        }}},
    }
    if lock:
        metrics["evidence_lock"] = evidence_lock(strategy="s", config="c", costs="k", data="d", model="m")
    return metrics

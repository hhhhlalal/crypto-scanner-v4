# Portfolio gate (P0.1)

`learning/governance/decision_gate.py` (`portfolio-gate-v1`) is the one verdict for a direction
model run. `research-report`, `learning_cli.py train` and the scheduled trainer all
call it. Plan item P0.1 in `docs/reviews/crypto-scanner-v4-ke-hoach-nang-cap.md`.

## Why

Review case C1: 20 days, 10 simultaneous signals a day, 4 slots. The average signal
earns +0.30% after costs, but which four are funded depends on the symbol tie-break.
The funded portfolio returned −10.26% or +18.68%, and the v1 report said `GO` for
both. It also said `GO` when only one of three walk-forward windows had trades.

## What it checks

| Group | Check | Default |
|---|---|---|
| evidence | `portfolio_metrics_version` | ≥ 3 |
| evidence | holdout funded positions (`accepted_positions`, not signals) | ≥ 100 |
| evidence | holdout active days (days with an open position) | ≥ 30 |
| evidence | walk-forward registered windows | ≥ 3 |
| evidence | walk-forward coverage (scored / registered) | = 1.0 |
| evidence | walk-forward funded positions | ≥ 150 |
| evidence | evidence lock complete (promotion only) | strategy, config, costs, data, model hashes |
| forecast | holdout AUC | ≥ 0.53 |
| economic | holdout portfolio return | > 0 |
| economic | block-bootstrap low of mean daily portfolio return (flat days are 0%) | > 0 |
| economic | holdout signal expectancy | > 0 |
| economic | walk-forward profitable windows / registered windows | ≥ 2/3 |
| economic | walk-forward compounded portfolio return | > 0 |
| economic | holdout portfolio max drawdown | ≥ −20% |

Any evidence failure gives `INSUFFICIENT_DATA`. A run stored before these inputs
existed (portfolio metrics v2 or older) is reference only and also gives
`INSUFFICIENT_DATA`. `GO` means "may start a forward paper trial", never real money.

## Promotion

`AdaptiveTrainer._promotion_decision` keeps its earlier checks (live mode, research-only
features, AUC/Brier, incumbent comparison) and then requires the same gate with a
complete evidence lock. Without evidence it returns `missing_portfolio_gate_evidence`.
This covers the no-incumbent branch and the direct `train` CLI. Each run stores
`evidence_lock` and `decision_gate` in `model_runs.metrics_json`.

Keep `LEARNING_AUTO_PROMOTE=false` and `train --candidate-only` in research
environments; `research_cycle.sh` already trains candidate-only.

## Walk-forward windows no longer overlap the holdout

The holdout is the last 15% of timestamps. Walk-forward windows now start at 46%, 59% and
72% (12% each) and keep only rows whose event time is before the holdout start minus the
label purge and whose label is known before the holdout starts. Before, the last window
started at 85% and reused most of the holdout. Each run stores `holdout_start_ms` and
the tested `windows`.

## Funnel fields (portfolio metrics v3)

`candidate_signals`, `accepted_positions`, `skipped_by_capacity`, `settlement_events`,
`calendar_days`, `active_days`, `settlement_days`, `daily_return_mean_pct`, and with
`robustness_draws > 0`, `daily_bootstrap`.

## Rollback

Revert the PR. Stored runs keep their JSON; v1 reports stay readable but are judged
`INSUFFICIENT_DATA` by v2. No database migration.

# Probability evaluation (P1.2c · `probability-evaluation-v1`)

`learning/probability_evaluation.py` judges a probability model by how well
its forecasts match outcomes and by the money made in each forecast band. It
fits, changes and serves nothing.

## Observations

One row per opportunity:

| Field | Meaning |
|---|---|
| `probability` | Forecast known at signal time, in [0, 1] |
| `outcome` | 0 or 1 for the event the forecast is about |
| `realized_net` | Net result if the account took it, else `None` |
| `phase` | `research` or `forward` |
| `strategy`, `version` | Grouping labels |

`rows_from_replay(events, branch, probability_field=..., target=..., phase=...)`
builds rows from one branch of the two-account replay. The probability is read
from what the setup captured at signal time. `target` is `fill` (did the
registered setup fill) or `net_profit_if_filled` (was the filled trade
profitable after costs, funded or not). `realized_net` is the funded trade's
net USDT, so band money is account money. Rows it cannot build are counted in
`skipped` by reason.

## Report

`evaluate(rows, bins=5)` gives, per strategy and version, for research and
forward:

- Brier score, base-rate Brier score and skill against it;
- expected calibration error and log loss;
- per forecast band: samples, mean forecast, observed rate, and the count, mean
  and sum of realized net. `enough_samples` is false under 20 rows;
- `research_to_forward`: the change in Brier, ECE, skill and realized net, per
  band too. A positive Brier or ECE change, or a negative net change, means
  forward is worse than research.

Accuracy, threshold scores and signal counts are left out on purpose
(`excluded_metrics`).

## Did the ML change anything?

`decision_impact(rows)` takes `rule_takes`, `ml_takes` and `realized_net` per
opportunity. When no decision differs, the impact is exactly zero. Otherwise it
is the net of opportunities the ML added minus those it dropped. If a changed
decision has no outcome, the figure is withheld. This is per-opportunity
accounting. The two-account replay remains the account-level comparison,
because it also counts the capital one decision frees for another.

## Order of comparison

As the plan sets it: the 80/20 model, then a pure rule, and only then an ML
filter or ranking (P1.2b's `rank_by`), each judged by this report and by the
replay's branch difference.

## Rollback

Revert the commit. Nothing else reads this module.

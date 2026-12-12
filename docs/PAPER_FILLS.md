# Paper fills and missing prices (P0.3)

Versions: rule-paper v2, `deploy/paper/paper_momentum.py` v2, rule-portfolio v3, trend-research v3.

## Fills

A decision fills at the **open of the first price bar that starts at or after
the decision time plus a fixed latency** (one minute by default). A decision at
11:37 fills at the 12:00 open. Before, rule-paper used the close of the hourly
bar before the decision and paper_momentum the 11:00 open: both are prices from
before the decision. A decision exactly on the hour waits for the next bar, so
the order of two events in the same millisecond never matters.

rule-paper stores, per coin: the signal bar, when the signal was ready (bar
close), the decision time and when the fill is due. The fill itself is read from
the store when the report is built, so it is "pending" until that bar exists and
fills in by itself when the data arrives. A bar more than `max_price_age_ms`
after the due time is a gap, not a fill.

## Missing prices

- A missing price never turns a position into cash. rule-paper keeps the target
  weight; a period whose held coin lacks its entry or exit fill is
  `price_pending`, and the next period is `cost_pending` because its trading
  cost depends on how the pending period drifted. Only `settled` periods count
  in the totals, and `forward.status` is `incomplete` while any period is
  pending. An unknown P&L is reported as missing, never as 0.
- In the backtest simulator a missing close inside a coin's history is a gap:
  the weight from before the gap is held (no trade at a price that does not
  exist), the mark carries forward (`stale_marks`), and the move across the gap
  is booked at the next real close. A held coin with no later price sets
  `exit_price_missing`; rule-portfolio and trend-research then refuse GO
  (`exit_price_missing_bars`, check `oos_exit_prices_known`).

## Trial lock

A rule-paper trial locks rule, parameters, basket, start, exchange, timeframes,
price source, fill rule, latency, maximum price age, fees, slippage and a hash
of the weight code. Any change raises an error naming the changed fields; use a
new trial id. paper_momentum writes `trial_lock.json` at its first decision and
records nothing once `config.json` no longer matches.

Trials recorded by v1 are kept untouched (old tables `rule_paper_trials` /
`rule_paper_decisions`, old `decisions.csv` header) but cannot be continued,
because their fills used prices from before the decision. v2 trials live in
`rule_paper_v2_trials` / `rule_paper_v2_decisions`.

## Not done here

- Settlement prices for delisted contracts: the exit stays unknown and blocks
  certification; no sourced settlement event is used yet.
- A period-by-period reconciliation of the paper path against the backtest on
  the same data.

Rollback: revert the commit. v2 tables can stay; v1 tables were never changed.

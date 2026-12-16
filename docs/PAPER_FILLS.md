# Paper fills and missing prices (P0.3)

Versions: rule-paper v2, `deploy/paper/paper_momentum.py` v2, rule-portfolio v4, trend-research v5
(delisting-settlement-v1).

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

## Delisted contracts (delisting-settlement-v1)

`learning/portfolio/contract_settlement.py` keeps settlement events in the table
`contract_settlements`: contract, settlement time, settlement price, `source`
(where the time and price come from) and `method`. A settlement without a source
is refused. Two sources more than 0.05% apart on the price, or more than a minute
apart on the time, make it `conflicting`, and a conflicting settlement is not used.

- Binance settles delisted USD-M perpetuals at the average index price of the
  30 minutes before delisting. `derive-index` rebuilds it from the 1m index-price
  archive on data.binance.vision (method `index_twap_30m`) and refuses when any
  of the 30 minutes is missing. The delisting time comes from the announcement:

      python -m learning.portfolio.contract_settlement derive-index --symbol FTT/USDT --settled-at 2022-11-14T08:00
      python -m learning.portfolio.contract_settlement record --symbol FTT/USDT --settled-at 2022-11-14T08:00 \
          --price 1.2345 --source "binance announcement"
      python -m learning.portfolio.contract_settlement list

- Backtest (`rule_portfolio.simulate`, rule-portfolio v4, trend-research v5): the
  settlement price is the close of the bar during which the contract settled (the
  last bar opening before the settlement time). The contract cannot be held from
  that bar on, closing it pays the usual cost per unit traded, and the flat,
  untraded archive bars after it are dropped (counted in `bars_after_settlement`,
  so a relisting under the same name is visible). Rules compute weights on the
  settled prices, so the benchmark does not keep a slot for a dead contract.
  `load_panel` owes no funding after the settlement, and none between the last
  archived funding settlement and the delisting when that is shorter than one
  funding interval; otherwise funding stays unknown.
- An exit that is still unknown blocks certification as before. Reports add a
  separate adverse scenario, `unknown_exit_adverse`: the held weight loses all of
  it (a long settles at 0, a short at twice its last price). It is a diagnostic
  and never certifies.
- Forward paper (`rule_paper`): a fill due at or after a known settlement is the
  settlement price at the settlement time (`fill_source = "settlement"`), and the
  period lists it in `settled_exits`. Recording a settlement also records the
  delisting time in `contract_lifecycle` (source `settlement:<source>`), so the
  funding check needs no funding settlement after it; a funding settlement due
  before the delisting and not stored still leaves the period `funding_pending`. Only fills that were
  pending forever change, so running trials keep their lock (`settlement_rule`
  is in the report).

Rollback for delisting-settlement-v1: revert the commit. The table can stay;
with it empty every result is the same as before apart from the version numbers.

## Paper against backtest, per period (paper-backtest-reconcile-v1, v2)

`python -m learning.research.paper_backtest_reconcile --trial-id ID [--db PATH] [--json out.json]`
reopens a recorded trial with its locked settings and compares each closed paper
period, from one decision to the next, with the backtest on the same data. It
reads only; it records nothing and places no order.

- **accounting**: the backtest engine (`rule_portfolio.simulate`) replayed on the
  paper's own fill prices, recorded weights and funding sums. Gross, funding,
  turnover (with drift since the last rebalance), cost and net must agree to
  0.000001 per settled period. `accounting_failures` lists the periods that do
  not; the command exits 1 when there is one.
- **timing**: the backtest as researched (daily closes, rebalanced every bar,
  flat before the trial's first decision) over the bars the paper position was
  held, compounded. `timing_difference_net` is paper net minus that. It is what
  next-open fills with latency and skipped days change, not an error.
- **weights**: the rule run on today's data must give the weights the trial
  recorded; `weight_mismatches` lists the decisions that differ, usually data
  that arrived after the decision.
- Periods that are `price_pending`, `cost_pending` or `funding_pending` are listed
  but not compared. A skipped day lengthens the period it falls in
  (`skipped_signal_bars`); it is never a period of zero return.
- Annualized returns use only the time held in settled periods.
  `opening_cost` is the first period's cost on each path; `closing_cost` is what
  closing the latest weights would cost now on each path, which neither books.

Rollback for paper-backtest-reconcile-v1: revert the commit. It adds a module and
changes no stored data and no existing result.

### Breakdown by side and by cause (paper-backtest-reconcile-v2, R1b-3 3/3, 13/12/2026)

v1 gave one number per period, `timing_difference_net`, with fee and slippage
as one cost and nothing per coin, so a weight mismatch, a fill away from the
close and a skipped day all landed in the same number. Each settled period that
has a backtest now carries `breakdown`:

- `positions`, per coin: paper and backtest weight; entry and exit fill price
  and time; the signal bar's close and the exit bar's close; how long after the
  bar closed each fill came (`entry_fill_delay_ms`, `exit_fill_delay_ms`); and
  how far each fill was from its close (`entry_fill_vs_close_pct`,
  `exit_fill_vs_close_pct`).
- `paper` and `backtest`: gross P&L, traded value (turnover as a share of
  equity), fee, slippage (each at the trial's own rate), funding and net. The
  backtest side also shows its bars. `funding_windows`: paper sums settlements
  in (entry fill, exit fill] per coin, the backtest in (open of the bar after the
  signal bar, open of the bar after the exit bar].
- `difference_by_cause`: paper net minus backtest net split into `position`
  (weight difference times the close-to-close move), `fill_timing_and_price`
  (paper weight times the fill move minus the close move), `rebalancing` (the
  backtest rebalances every bar, paper holds between decisions, including
  skipped days), `funding`, `fee`, `slippage` and `compounding` (the backtest
  compounds per bar). They add up to the difference exactly; `unexplained` is
  the rounding left (about 1e-17 in the tests).
- The summary totals each cause over the periods (`difference_by_cause`), names
  the `largest_cause`, gives `max_unexplained`, and carries one plain line per
  cause in `explanations`. A period with no breakdown says why in
  `breakdown_missing` (`paper_not_settled`, `backtest_unknown`, `close_missing`).

The accounting check and its exit code are unchanged. Tests:
`tests/test_r1b3_reconcile_breakdown.py`. Rollback: revert the commit; it reads
only and changes no stored data.

Rollback: revert the commit. v2 tables can stay; v1 tables were never changed.

# Funding completeness (P0.4)

`learning/storage/datasets.py` `funding_coverage` is the one check that decides
whether stored funding can be summed over a holding window `(entry, exit]`.
It is used by labels and replays (`attach_realized_funding`,
`realized_funding_between`) and by rule-paper periods.

- The contract's schedule is `funding_interval_hours` (8 when unknown). The sum
  is returned only when a stored settlement lies within 1.5 intervals of both
  edges and no settlement the schedule expects inside the window is missing:
  before the first stored one, after the last one, or in a gap between two.
- A window with no settlement inside, bracketed by stored ones, is a confirmed
  0. A stored rate of 0 is a settlement. A missing settlement makes the result
  `None` with `realized_funding_status = "incomplete"`; a contract with no
  history at all is `"no_history"`.
- A settlement exactly at entry is outside and one exactly at exit is inside.
  An expected settlement within 5 minutes of either edge cannot be ordered
  against the trade, so it counts as missing.
- `rule_portfolio.load_panel` marks bars inside a gap in a contract's
  settlement history (and before its first settlement) as unknown funding
  (NaN), not 0, with the schedule read from the history's typical spacing.

Case C5 (8h schedule, 25h hold, hour 16 missing) now returns "incomplete";
with hour 16 stored it returns 0.0003.

## Backtest bars with unknown funding (R1a)

`rule_portfolio.simulate` (rule portfolio and trend research) used to drop every
bar where any coin lacked the next funding value, held or not. One missing
cell on a shock day turned an out-of-sample loss of -14.18% (`NO_GO`, 199 bars)
into a gain of +7.15% (`GO`, 198 bars). Now (`RULE_PORTFOLIO_VERSION` 5,
`TREND_RESEARCH_VERSION` 6):

- Funding is required only for coins held over the bar. A coin not held never
  removes a bar, whatever its funding data says; a stored 0 is known funding.
- A held coin with unknown funding keeps its bar with the known price move and
  cost. `funding` and `net` are NaN there, `funding_pending` counts the coins
  and `funding_pending_symbols` names them; `net_known_part` is the part that is
  known. Unknown funding is never charged as zero.
- Only the last bar, which has no next bar by design, is left out.
- Reports show `funding_pending_bars`, first and last pending bar and the coins
  before any statistic. Statistics then use the known part (`net_basis`
  `known_part`). A family with a pending bar out of sample, or with a pending
  bar in sample for any of its parameter sets (the pick would come from a cut
  sample, so `chosen_params` is empty), reads `PENDING_DATA`, never `GO`. The
  report reads `GO` only if a family passes, else `PENDING_DATA` if one is
  pending, else `NO_GO`. `summarize` on a series with a pending bar returns
  `status = "pending_data"` and no statistics.
- Funding used as a carry signal is untouched: a rule still reads whatever
  funding is known at each close; only the settlement side changed.

Effect on earlier reports: bars that were dropped because a coin not held had
no funding come back, and bars where a held coin's funding is unknown (for
example after the last archived settlement) now make the result
`PENDING_DATA` instead of being cut off. Rerun reports before comparing them.

Left for R1b: `load_panel` does not yet read the per-contract schedule, listing
and delisting times or conflicts of funding-schedule-v1 (a conflicting
settlement should become NaN in the panel), and a held coin's missing exit
price still changes the cost booked before it (`exit_price_missing` blocks
`GO`, but appending later prices changes earlier rows).

Rollback for R1a: revert the commit; no stored data changes.

### R1a review fixes (12/12/2026)

Review of #120 found four problems; `RULE_PORTFOLIO_VERSION` 6,
`TREND_RESEARCH_VERSION` 7:

- P1-1. The bar holding the last stored settlement counted as complete. BTC's
  November file ends at 30/11 16:00, so the 30/11 bar (which also owns 01/12
  00:00) summed two of three settlements, and loading December changed it with
  no flag. `load_panel` now keeps that bar NaN until the settlement due after
  the last stored one (one latest step later, two minutes of timestamp
  tolerance) falls after the bar closes. A gap is a step more than 1.5 times
  the typical step on both sides, so a schedule moving from 4 h to 8 h is no
  longer read as gaps. A contract with one stored settlement has no schedule
  and stays unknown.
- P1-2. Rule research said `PENDING_DATA` for every family on multi-coin data,
  because prices run past the monthly funding archive and some coins' funding
  starts after their prices. Both researches now measure inside
  `evaluation_window` (data-coverage-v1), decided from the data alone and the
  same for every rule: a coin is tradable from its first known funding, and the
  window ends at the last bar whose funding is known for every coin still
  trading at the end. The report shows `evaluation_window` (end, rows after it,
  late coins). A hole inside the window still leaves a held coin pending.
- P2. A check no funding value can change (too few out-of-sample bars; an
  unknown exit, when the parameter choice is not blocked) makes the family
  `NO_GO` even with pending funding; `certain_failures` names it and the
  pending bars are still shown. `data_quality` counts whole bars missing from
  the prices. Side numbers say their basis (`funding_basis`, `net_basis` on
  stress, one-bar-late, yearly rows and trials). Rows out of time order or
  duplicated, and funding rows with no price bar, raise `ValueError` instead of
  giving wrong numbers.
- Paper trial: a `carry` trial waits (`signal_funding_pending`) while the
  signal day's funding is incomplete, rather than record a decision on a
  partial day. A coin whose funding was already unknown the day before is not
  waited for.

Real BTC and 20-coin archives are not in the repository; the cases are rebuilt
from their shape in `tests/test_r1a_review.py`. Rerun reports before comparing.

Rollback for the review fixes: revert the commit; no stored data changes.

### R1b-1: research reads the same funding schedule (13/12/2026)

Labels, replays and the paper ledger already read funding-schedule-v1, but
`rule_portfolio.load_panel` (rule research, trend research, the rule-paper
signal panel and `paper_backtest_reconcile`) read only the stored rates. When a
second source restated a held coin's settlement, research charged the first
stored value and could still say `GO`: on a two-coin panel with a 3% dispute on
day 300, both rule research (`tsmom`) and trend research said `GO`, LONG and
SHORT, with no pending bar. Now (`RULE_PORTFOLIO_VERSION` 7,
`TREND_RESEARCH_VERSION` 8) `load_panel` applies the contract's schedule:

- A bar holding a disputed settlement (rate, interval, or one stored after
  delisting) is NaN, never the first stored value; a held coin there makes the
  family `PENDING_DATA`. A coin not held is not affected, so `GO` stays
  reachable. Sources that disagree on the listed life leave the whole column
  NaN.
- Where a source gave a settlement's interval, the settlement before it must
  be stored one interval earlier; otherwise the bars between are NaN (a missing
  settlement after a move to 4 h, or one off the observed schedule). The last
  stored settlement's observed interval decides when the next one is due.
- No settlement is due before listing or after delisting: bars outside the
  listed life owe 0, the first bar after listing is complete when the first
  stored settlement is the one due after it, and the bars after the last
  stored settlement are complete when the delisting comes before the next one
  was due.
- Every research bar now equals `realized_funding_between` over the same
  `(open, next open]` (paper and labels), or is NaN where that returns None
  (tested for a rate dispute, an interval dispute, an off-schedule settlement
  and clean data).
- Reports show `funding_conflicts` (per contract: each disputed settlement
  with `status` `conflicting`, the `reason` (`rate_disagrees`,
  `interval_disagrees`, `settlement_off_observed_schedule` or
  `settled_outside_listed_life`, read from the listed life, or
  `schedule_conflict`), the sources on both sides (the stored side is named by
  the sources that reported an interval for that settlement, since
  `funding_rates` keeps no source) and both values where stored) and
  `funding_lifecycle_conflicts`, with a line in the markdown. Reading the
  sources adds one query per disputed settlement.
  The stored rows are not changed.
- The schedule is read once per contract (a fixed number of queries), not per
  bar. Appendix B of `docs/reviews/agent-trao-doi.md` is
  `tests/test_r1b_funding_conflict.py`: BTC, 0.0001 and 0.0003 for day 310
  08:00, labels `conflicting`, the panel 0.0003 and `GO` before, NaN and
  `PENDING_DATA` after.

Not in R1b-1: a held coin's missing exit price still changes earlier cost when
prices are appended (fixed in R1b-2 below), and the exit fee on a partial
take-profit (separate PR).

Rollback for R1b-1: revert the commit; no stored data changes. Reports from
version 6 and 7 can differ only where the schedule tables hold a conflict,
an interval or a listed life.

### R1b-2: a bar's result never reads a later price (13/12/2026)

`simulate` used `close.bfill()` to decide whether a held coin had a later price.
Without one, the coin was dropped from the position on the very bar it was
bought, so the entry fee was not booked and the bar counted as known. Loading
the later prices changed that bar's cost and result after the fact, and the
parameter choice and certification read those bars.

Example (spec in docs/reviews/agent-trao-doi.md): A closes 100, 100, -, -, 95, 95
and B stays at 100; the rule holds all in A from bar 1. With the first 3 or 4
bars, bar 1 booked cost 0 and net 0.0; with all 6 it booked the 7 basis points.
On the appendix B series for A and B (funding 0), with A deleted from row 150,
`tsmom` lookback 10 and 20 both hold A at bar 149: rule and trend research chose
lookback 20 and said `GO`, and bar 149 booked a sale of A (cost 0.035%) that
the full data never makes.

Now (`RULE_PORTFOLIO_VERSION` 8, `TREND_RESEARCH_VERSION` 9):

- Holdings, turnover and cost use only closes up to the bar (`close.ffill()`).
  The entry fee is booked on the bar of the trade, whatever comes after. A value
  that is known never changes when prices are appended.
- A held coin with no later close in the data cannot be marked: the bar's
  `gross` and `net` are unknown (NaN), `net_known_part` keeps the known part,
  and `unpriced_held` counts such coins. The coin stays held (it cannot be sold
  without a price), so later bars stay unknown until a price or a sourced
  settlement (#117) arrives. `exit_price_missing` still marks the first such bar.
- A parameter with an unpriced holding in sample cannot be chosen
  (`params_with_unpriced_exit_in_sample`; trend check
  `in_sample_exit_prices_known`): the family reads `PENDING_DATA`, never `GO`.
  Out of sample, `unpriced_held_bars` must be 0 to pass.
- The adverse scenario (`unknown_exit_move`) sells the coin on its first unknown
  bar at the adverse price and holds nothing after it.
- With a verified settlement price the exit is known: the choice and the
  verdict are made as before.
- `paper_backtest_reconcile` skips a period that still holds an unpriced coin.

Tests: tests/test_r1b2_no_future_prices.py (7 of 8 fail on main 9516a3d).

Rollback for R1b-2: revert the commit; no stored data changes. Reports from
version 7 and 8 differ only where a held coin has no later close.

### R1b-3: a verdict covers the period asked for (13/12/2026)

Before this, both researches measured whatever rows were left. On a two-coin
panel where `tsmom` is `GO` over 199 out-of-sample bars:

- deleting bar 250 left 198 bars and still said `GO` (the bar was only counted
  in `data_quality`);
- after a 40% drop on the last bar (`NO_GO` over 199 bars), deleting that bar,
  or keeping its row with no price, gave `GO` over the 198 bars before it;
- prices running past the funding archive were cut at the archive with no
  cutoff anyone chose;
- with funding stored up to the last bar's close, `load_panel` still left that
  bar's funding unknown (its close was open-ended), so the window always
  stopped a bar early and the drop into the last bar was never measured.

Now (`RULE_PORTFOLIO_VERSION` 9, `TREND_RESEARCH_VERSION` 10):

- `rule-research` and `trend-research` take `--end YYYY-MM-DD`: the bars that
  open that day (UTC) are the last of the period. Without it the period runs
  to the last bar closed now, so a panel that stops earlier shows the bars it
  lacks. `evaluate_rules` and `evaluate_trend_rules` take `end_ms` and
  `end_stated`.
- Every report has `measurement` (measurement-scope-v1): requested start and
  end, whether the end was stated, the last expected bar, the measured span,
  what was left out (after the stated end, funding not known at the end,
  before a coin's first known funding), `missing_bars` with the first and last,
  bars whose funding is not settled for a held coin per family, and
  `blockers`. The markdown opens its coverage lines with the same facts.
- A blocker keeps every family from `GO` for the whole period: a bar of the
  period absent or with no price (`missing_bars`); the funding archive ending
  before the prices with no end stated (`cutoff_not_stated`, with
  `suggested_end_ms`); a stated end after the last bar with known funding
  (`requested_end_after_known_funding`). A check no missing bar can change
  still gives `NO_GO`; otherwise the family is `PENDING_DATA`.
- A shorter window counts only when its end is stated: with `--end` at the
  last bar with known funding, the verdict equals the hand-cut panel, and the
  rows after it are reported as left out. A 20-coin daily panel with monthly
  funding files reaches `GO` and `NO_GO` this way.
- `load_panel` closes the last bar one timeframe after it opens, and ignores
  settlements after that close, so stored funding up to the last close makes
  the last bar complete.
- `trend_research.tradable_panel` keeps which bars had a price
  (`priced_bar_ms`), so a bar it blanks for unknown funding is a funding tail,
  not a missing bar.

`tests/test_r1a_review.py` now states the end in the two 20-coin cases; without
it the same panel is not `GO` and names the end to state
(`tests/test_r1b3_measurement_scope.py`).

Rollback for R1b-3: revert the commit; no stored data changes. Reports differ
where a bar is missing, where the funding archive ends before the prices (no
longer a verdict without `--end`), and on panels whose funding reaches the last
bar's close (one more out-of-sample bar).

### R1b-3 (2/3): gaps inside the period, early NO_GO and the known part (13/12/2026)

`RULE_PORTFOLIO_VERSION` 10, `TREND_RESEARCH_VERSION` 11 (9 and 10 are
R1b-3 (1/3), PR #140), `price_gap_rule`
held-price-gap-v1, rule-paper `reference_rule` known-part-reference-v1.

- P2-2. A held coin with no price at the end of a bar inside the period, while
  other coins still have one (so the row is not a missing bar), keeps its weight
  and is marked at its last price; the move is booked when the price is back.
  The total is right, but how the move splits between the two bars is not
  known, and that split changes Sharpe and the bootstrap. Before, such a family
  could still say `GO` (two coins, 400 days, one missing close of the held coin
  on an out-of-sample day: `GO` over 199 bars with `stale_marks` 1). Now the
  family is `PENDING_DATA` with `pending_reasons` `held_price_missing`, and the
  out-of-sample block shows `stale_marks`, `stale_mark_bars`,
  `stale_mark_symbols` and `first_stale_mark_ms`. Trend research has the check
  `oos_prices_known`. A gap on a coin not held changes nothing; loading the
  price gives the verdict back. In trend research a zero-volume bar that
  `tradable_panel` blanks inside a held coin's history counts the same way.
- P2-1. `NO_GO` before the data is complete only when a check no missing value
  can change has failed (too few out-of-sample bars; an unknown exit when the
  choice is not blocked), as in #127. No funding cap is assumed: a pending bar
  whose known part loses money still reads `PENDING_DATA`. Every family now has
  `pending_reasons` (`funding_pending_out_of_sample`,
  `funding_pending_in_sample`, `exit_price_missing_in_sample` for R1b-2's
  unpriced in-sample exit, `held_price_missing`), filled for an early
  `NO_GO` too, and the Markdown verdict says what decided it and what waits,
  for example `NO_GO (too few out-of-sample bars; 1 bar waits for funding)`.
- P2-3. Numbers on the known part are marked `*` in both research Markdowns,
  with one line saying what the known part is. The rule-paper backtest
  reference (`backtest_reference`) keeps `status` `pending_data` when a held
  coin's funding is pending, and adds `known_part` (labelled `net_basis`
  `known_part`) with the pending bars and coins; the Markdown shows those
  numbers with `*` and a line `Backtest reference waits for funding on N of M
  bars (coins, first on date)`, instead of `n/a` in every cell. Price gaps and
  unknown exits in the reference get a line too. A complete reference is
  unchanged. `RULE_PAPER_VERSION` is unchanged: it is part of a running trial's
  lock, and only the report changed.

Not checked on real archives (none in the repository); the cases are in
`tests/test_r1b3_gaps_and_reports.py`. Rollback: revert the commit; no stored
data changes.

## Per-contract schedule (funding-schedule-v1)

`learning/sources/funding_schedule.py` keeps what is known about each contract's
funding schedule, next to the stored settlements:

- `contract_lifecycle`: listing and delisting time per contract and source
  (exchange metadata `onboardDate` / `deliveryDate`, read on every scan; a
  far-future delivery date means no delisting). The first listing time seen is
  kept; a delisting time can arrive later.
- `funding_interval_observations`: the interval a source reported for one
  settlement (the Binance archive's interval column).
- `funding_conflicts`: a source that restates a stored settlement with another
  rate, or reports another interval for it. The stored row is not changed; the
  disagreement is kept with both values.

`funding_coverage` uses this when a schedule is passed (labels and replays
always pass it):

- New status `"conflicting"`: a disputed settlement inside the window, sources
  that disagree on the listed life by more than a day, a stored settlement
  before listing or more than 2 minutes after delisting, or a settlement that
  does not fit the observed intervals. The sum is `None`, as for incomplete.
- A window wholly outside the listed life is a confirmed 0, even with no
  history. A window is clipped to the listed life, so a hold across a
  delisting needs no settlement after it.
- When every settlement near the window has an observed interval, the expected
  settlements follow those intervals one by one (an 8h to 4h change is
  followed); otherwise the old rule with one assumed interval is used
  (`basis = "assumed_interval"`).
- The paper ledger's FUNDING reconciliation (`funding_settlement.py`) keeps
  the estimate when a settlement in the hold is disputed, and accepts the
  delisting time as the end of a hold that closed at delisting.

Not done here: `rule_portfolio.load_panel` still reads the interval from the
history's spacing, and `deploy/paper/paper_momentum.py` still relies on whole
published monthly funding files. Exchange-API funding rows carry no interval,
so contracts fed only from the exchange API keep the assumed-interval rule.

Rollback for funding-schedule-v1: revert the commit. The three new tables can
stay; with them empty every result is the same as before, except that a
restated rate now shows as conflicting.

Rollback: revert the commit; no stored data changes.

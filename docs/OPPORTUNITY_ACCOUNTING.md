# Opportunity accounting (P1.2a · `opportunity-accounting-v1`)

The two-account replay in `learning/research/economic_portfolio.py` already runs the
baseline and the candidate on two independent simulated accounts, with the same
starting capital, feed, limits, costs and arrival order. This version adds
three things to its report. It changes no trading path.

## One final state per opportunity

Each branch has `opportunity_accounting`. Every setup or opportunity event gets
one row, keyed by `opportunity_id` (or the event's position in the feed when the
feed has no id). An id seen several times keeps the furthest state it reached.

| State | Final | Meaning |
|---|---|---|
| `captured_non_entry` | yes | Captured as an opportunity the scanner did not enter; the reason is its captured status |
| `filtered` | yes | The branch's admission filter refused it (`filtered_method`, `filtered_regime`) |
| `missing_geometry` | yes | The branch asked for a plan variant the capture does not hold |
| `rejected_at_registration` | yes | Invalid, duplicate intent, already active, ranked out |
| `ranked_out_by_policy` | yes | The branch's ranking policy left it out of its batch; the reason is its rank (`rank_N`). See `OPPORTUNITY_RANKING.md` |
| `unfilled_expired` | yes | Registered, never filled |
| `pending_unfilled` | no | Registered, still waiting at the end of the feed |
| `filled_not_funded` | yes | Filled virtually but the account refused it; the reason is the allocation status. Its outcome stays as counterfactual information and no money is booked |
| `funded_open` | no | Funded and still open |
| `funded_closed` | yes | Funded and closed; the reason is the exit |
| `void_untrusted` | yes | Closed on an outcome the matcher does not trust |

`unresolved` counts rows whose state is not final.

## Money checked against the ledger

`money_reconciliation` checks that the account balance equals the branch's own
event ledger (`account-ledger-v1`), and that each closed position's net P&L
equals what the ledger booked for that trade. A mismatch adds the blocker
`branch_money_does_not_match_ledger`.

## Why two branches differ

`branch_comparison` (in the report, and in each stress scenario) splits the
candidate's closed net P&L minus the baseline's into parts that add up exactly
(`check_usdt` is the remainder, zero up to rounding):

- `sizing`, `cost`, `fill_and_path` for opportunities both branches closed;
- `displaced_in_<branch>` when that branch filled the opportunity but its
  account state refused it: no free margin, risk budget, correlation, circuit
  breaker, or a size cut to the remaining risk budget that fell under the
  contract minimum;
- `unsettled_in_<branch>` when that branch still holds it open;
- `selection_only_in_<branch>` otherwise.

It also gives margin × time held (`capital_occupied_usdt_hours`) and the number
of displaced opportunities per branch.

## R6 · Margin held, tranche by tranche

`capital_occupied_usdt_hours(ledger, as_of_ms)` reads `margin_tranches` that
`economic_portfolio._ledger` attaches to each position from the ledger's own rows:
the RESERVE row (time, `margin_usdt`) and each RELEASE row (time,
`released_margin_usdt`). Each tranche counts until its own RELEASE, and nothing
counts after `as_of_ms`, even for a position closed later. A release larger than what
is still held only empties it.

Agent 2's check: the entry at second 1 reserves 2.2 USDT. With margin release on,
1.1 USDT returns at the partial at hour 4 and 1.1 at the close at hour 20, giving
9.899389 USDT-hours at hour 5 and 26.399389 at hour 20. With release off the figures
are 10.999389 and 43.999389. Before R6 the closed position counted 43.999389 at every
report time.

Rows without tranches, such as older reports or hand-built rows, keep the whole
`margin_usdt` from open to close, now also cut at `as_of_ms`.

## Scope of conclusions

`selection_scope` says whether the feed holds opportunities ranked past the top
5 cut (`signal_rank`, `ranked_count` in setup metadata). Without them, the
scope is `top5_only` and `conclusion_limit` says that conclusions hold only
inside the top 5.

## R2a · Close result and settled result (`opportunity-accounting-v2`)

A position's `net_pnl_usdt` is fixed at its close. Funding settlements published
later are booked as new ledger rows, known after the close (R2a,
`docs/ACCOUNT_LEDGER.md`). In ca 2 of the 13/12 handoff the trade closed at
+0.087493 USDT and settled at -0.023708 USDT.

Before v2, `reconcile_branch` compared the close figure with every row booked for
the trade, so a correct ledger read as a mismatch of -0.111200139 USDT and the
economic report was blocked with `branch_money_does_not_match_ledger`. The
reports also counted that trade as a win.

v2 keeps the check independent per trade, from the ledger rows themselves:

- the rows known when the trade's `SETTLE` row was written must equal the
  position's `net_pnl_usdt` (`close_rows_differ_from_position` otherwise);
- the sum of every row booked for the trade must equal
  `account_ledger.trade_outcomes` without `known_by_ms`
  (`ledger_rows_outside_trade_outcomes` otherwise), so money in a kind that the
  settled result leaves out is caught;
- a trade whose settled result differs from its close result is listed in
  `adjusted_after_close` with both figures. That is not a mismatch.

The result adds `settled_net_pnl_usdt` next to `closed_net_pnl_usdt`.

Economic replay reads the settled result for its report. Each closed position
carries `settled_net_pnl_usdt` and `adjusted_after_close`. `net_pnl_usdt`,
expectancy, profit factor, daily blocks and `compare` use the settled figure.
`metrics.closed_net_pnl_known_at_close_usdt` keeps the close figure. In
`compare`, the change between close and settlement is its own part,
`adjusted_after_close`, so `check_usdt` stays 0.

Decisions inside the replay are not changed: they read the ledger at the replay
clock with `known_by_ms` (R2a, Agent 2).

### P0.1 · Funding settled inside the replay

Agent 2's review of #148 (`docs/reviews/review-pr148-r2a.md`) found three gaps, all fixed here:

- a captured funding row is stored with the feed's `received_ms` as its receipt time
  (`append_funding_rates(..., replay_received_ms=...)`, #152), so a replay gives the same
  report whatever the machine clock reads;
- after each funding event the replay runs `sync(observe_at_ms=clock)`, so a closed
  position's funding is settled as soon as the evidence is in, without waiting for
  another trade to fill. Repeats, missing marks and disagreeing sources keep the
  estimate, as `funding_settlement` already decides;
- when a report row carries `settled_net_pnl_usdt`, `reconcile_branch` compares it with
  the sum of the trade's ledger rows. A non-finite value or a difference above
  0.000001 USDT is a mismatch (`settled_differs_from_ledger`), even when the account
  total matches. Rows without the column are checked as before.

## Rollback

Revert the commit. Saved reports keep verifying: the report version is
unchanged and the new fields are additions. Reverting v2 brings back the false
mismatch for trades with funding settled after the close.

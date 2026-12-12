# Opportunity accounting (P1.2a · `opportunity-accounting-v1`)

The two-account replay in `learning/economic_portfolio.py` already runs the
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

## Scope of conclusions

`selection_scope` says whether the feed holds opportunities ranked past the top
5 cut (`signal_rank`, `ranked_count` in setup metadata). Without them, the
scope is `top5_only` and `conclusion_limit` says that conclusions hold only
inside the top 5.

## Rollback

Revert the commit. Saved reports keep verifying: the report version is
unchanged and the new fields are additions.

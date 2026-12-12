# Account ledger (account-ledger-v1)

`paper_account_ledger` is an append-only record of every money step of a paper
position. SQLite triggers refuse UPDATE and DELETE. A correction is a new
`ADJUSTMENT` row with `reverses_entry_id`, so the original stays readable.

| kind | when | amount |
|---|---|---|
| `RESERVE` | the portfolio funds a position | 0 (margin and risk in metadata) |
| `FILL` | the same moment | 0 (contracts and price) |
| `REJECT` | a gate or exchange rule refuses the position | 0 |
| `PRICE_PNL` | settlement | price PnL from the executed prices |
| `COSTS` | settlement | minus the tracker's cost-model estimate |
| `ADJUSTMENT` | balance floor, correction, or a balance from before the ledger | signed |
| `RELEASE`, `SETTLE` / `VOID` | settlement | 0 |

Each row has `occurred_at_ms` (when it happened) and `known_at_ms` (when the
system knew it). `balance(..., known_by_ms=t)` gives the balance as it stood at
a decision; without it, the balance as later settled.

Row ids come from account, trade, kind, leg and time. Replaying a step,
restarting, or feeding late data in another order cannot book money twice, and
a replay with a different amount raises `LedgerConflict`.

`PaperPortfolio.sync()` now returns `ledger`, the result of `reconcile`: the
ledger balance against the stored realized balance, within 0.000001 USDT. An
account that was settled before this version gets one opening `ADJUSTMENT`
the first time it starts.

## Open positions

An open position now carries its entry cost at once: notional times the entry
fee plus slippage (fee only when the fill walked the book, since that slippage
is already in the fill price). The exit fee and slippage are reported as
`open_exit_cost_reserve_usdt` and not booked, so nothing is charged twice when
the tracker's round-trip cost lands at settlement. Sizing reads this equity.

Funding cash per settlement for USD-M linear contracts is
`-side x base quantity held x mark x rate` (`funding_cash_flow`). The plan's
example, LONG 3 units at 100 and 0.01% then 2 units at 110 and 0.02%, is
-0.074 USDT.

## Not done yet

- Per-period `FUNDING` and `FEE` rows from exchange settlements, replacing the
  cost estimate through one reconciling adjustment. Costs are still booked as
  one estimate at settlement.
- Dashboard, high-water mark, drawdown, circuit breaker and allocation still
  read the balance column; the ledger runs beside it and is checked against it.
- Margin is released only at the final close, as before.
- A per-report removal of the `runtime_funding_is_context_estimate` block.

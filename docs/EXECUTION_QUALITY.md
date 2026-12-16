# Execution quality (P1.1)

## Fill labels (fill-quality-v1)

Every funded PAPER entry, partial take-profit and exit on the live quote path
now records which data its price rests on. The price and quantity of the fill
do not change; only the label is new.

| Label | Meaning | Approximate |
|---|---|---|
| `within_touch` | The quantity fits inside the size quoted at the best price | no |
| `book_walk_fresh` | Walked the stored ladder, which is no older than `PAPER_BOOK_WALK_FRESH_LADDER_AGE_MS` (2 s, the same as the quote age) | no |
| `book_walk_stale` | Walked a ladder older than that (it is still used up to `PAPER_BOOK_WALK_MAX_LADDER_AGE_MS`, 15 min) | yes |
| `beyond_touch_unpriced` | The quantity is larger than the best-price size and no valid ladder priced the rest, so all of it was booked at the best price | yes |
| `touch_quantity_missing` | The quote had no size | yes |
| `unfunded` | No funded position, so no quantity to compare | – |

Entries keep the label in `paper_trades.entry_fill_json`; partials and exits
keep it in the event's `metadata_json` with `exit_quantity_base` and
`touch_quantity`. Rows written before this version, and every fill from the
candle engine, carry no label and count as approximate (`unlabeled`).

`learning.execution.fill_quality.summary(conn)` gives the share of approximate fills per
strategy, version and leg, and a confidence for review:

- `full`: no approximate fill.
- `reduced`: some, at most `max_approximate_share` (5% by default, a registered
  policy value, not tuned to results).
- `blocked`: more than that. `research_cohort.audit_database` then adds the
  blocking reason `approximate_execution_data` and reports the summary under
  `fill_quality`.

`learning.execution.costs.cost_breakdown(conn)` gives the cost of closed
positions in bps of entry notional (mean, p50, p95) by symbol, UTC hour of
entry, notional size and volatility (ATR at signal over price).

## Where depth data exists

| Path | Entry | Stop and take-profit |
|---|---|---|
| Live quotes (`_live_matching`) | Best price and size of the quote. With `PAPER_BOOK_WALK_ENABLED`, the ladder stored at signal time, shifted to the current best price | Best price only, full quantity, no ladder. The label shows when the quantity exceeded the quoted size |
| Execution replay, `book_walk` scenario | Signal-time ladder, sizes cut by `depth_haircut` | Same signal-time ladder at signal mid, not the book at exit time |
| Execution replay, other scenarios | Fixed bps slippage | Fixed bps slippage |
| Candle engine, rule-paper, paper_momentum | Bar prices and fixed slippage, no depth | Same |

The stored ladder is one snapshot per signal. No path rebuilds the book from a
recorded depth stream, so no path proves that the liquidity was still there.

## Fees

`BACKTEST_FEE_BPS_PER_SIDE` is 5 bps per side on every live and replay path, a
taker-level rate. Nothing assumes maker fills. The repo holds no record of the
account's own fee tier, so a second "account fees with evidence" case can only
be added once such a record exists.

## Not done yet

- The fresh-ladder age of 2 s is set to the quote age, not measured. Locking it
  from recorded data needs a captured depth stream (see P1.1b/c).
- Post-fill price moves at 1/5/30/60 s and per-stage latency percentiles.
- Replay tests that future data cannot change past decisions, and that higher
  costs on fixed fills never improve P&L.

Rollback: revert the commit. Only labels and report fields were added; set
`PAPER_BOOK_WALK_FRESH_LADDER_AGE_MS` to `PAPER_BOOK_WALK_MAX_LADDER_AGE_MS` to
stop marking old ladders as approximate.

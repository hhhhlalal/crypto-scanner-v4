# Partial take-profit (partial-exit-v1)

`partial_tp_fraction` is the share of the position closed at TP1. A missing
value defaults to 0.5; an explicit 0 is stored as 0.

| fraction | TP2 set | mode | what happens |
|---|---|---|---|
| 0 | yes | `FULL_AT_TP2` | nothing closes at TP1; the whole position runs to TP2 or the stop |
| 0 < f < 1 | yes | `PARTIAL` | part closes at TP1, the stop moves to entry, the rest runs |
| 1, or no TP2 | – | `FULL_AT_TP1` | everything closes at TP1 |

This matches the candle engine, where the fraction is the share closed at the
partial level and 0 means no partial. Trades stored before this version
(`exit_policy_version` NULL) keep the old live reading, where any fraction
outside (0, 1) closed everything at TP1, so earlier paper history replays
unchanged.

## Quantity

The partial is sized in contracts from the open portfolio position:
`exit = floor(filled_contracts * fraction / quantity_step) * quantity_step`.
The rounding policy is locked as `floor_step_else_full_tp1`: if the exit or the
remainder would be below one step or the minimum quantity, the whole position
closes at TP1 and `partial_rounding_reason` records why. The opening order's
minimum notional is not applied to this reduce-only exit.

Stored per trade: `entry_quantity`, `partial_exit_quantity`,
`remaining_quantity` and `partial_fraction_applied` (exit / entry). PnL, cost
and portfolio marks use the applied fraction, so
`entry_quantity = partial_exit_quantity + remaining_quantity` holds and no
fractional contract is booked.

A tracker trade with no open portfolio position (for example one the portfolio
rejected for exchange rules) keeps the configured ratio and is marked
`filled_quantity_unknown`: it has no contract evidence.

## Target level

The status enum still says `TP1` for any profit exit, because many reports key
on it. `exit_target_level` (1 or 2) says which target was actually reached,
including a gap straight past both.

## Remainder after the partial (partial-remainder-v1)

`PLAN_PARTIAL_REMAINDER_COSTS` (default `true`; `false` restores the earlier
full-size accounting).

- **Funding**: settlements up to the partial are paid on the full size, later
  ones only on the share still held:
  `funding = before + (1 - applied fraction) * (full hold - before)`. This holds
  in the live matcher, the candle engine (split at the close of the partial bar)
  and the execution replay. Measured settlements are used for both spans when
  the whole hold has them; otherwise both spans use the schedule estimate, so
  the two parts never mix sources. The stored
  `realized_funding_rate_sum_long` stays the market sum for the whole hold.
- **Candle engine**: the partial is sized in contracts from the open portfolio
  position, with the same floor-to-step rule. Its partial sits at an
  intermediate level, not at TP1, so the locked policy there is
  `floor_step_else_no_partial`: if the exit or the remainder would be below one
  step or the minimum quantity, the partial is skipped and the whole position
  runs on. The size is stored once (`partial_fraction_applied`, quantities and
  `partial_rounding_reason`) and reused by every replay and restart. A partial
  already booked by ratio, before the position was known, keeps that ratio and
  is marked `filled_quantity_unknown`.
- **Execution replay**: the partial is sized from the simulated fill in the
  same way; rows carry `partial_sizing` and `partial_remainder_version`.
- The historical funding audit weights settlements after the partial by the
  applied fraction, not the configured one.

The margin of the closed part is freed at the partial (margin-release-v1, see
ACCOUNT_LEDGER.md).

## Case C7: breakeven of the scalp geometry (regression test)

tests/test_c7_breakeven_geometry.py runs the plan's case C7 through
`PaperTradeTracker` with valid exchange rules and enough quote size. A LONG
plans in at 100, SL 99.80, TP1 100.24, TP2 100.384. Half closes at TP1, and the
rest goes back to the fill or on to TP2. Fee is 5 bps and slippage 2 bps per
side. The test locks the three outcomes (% of notional) and the TP1 hit rate
needed to break even when half of the TP1 hits go on to TP2:

| fill | extra per round trip | SL | TP1 then fill | TP1 then TP2 | TP1 rate to break even |
|---:|---:|---:|---:|---:|---:|
| 99.94 | 0 | −0.2800% | +0.0100% | +0.2320% | 69.8% |
| 100.00 | 0 | −0.3399% | −0.0201% | +0.1718% | 81.8% |
| 100.02 | 0 | −0.3598% | −0.0301% | +0.1517% | 85.5% |
| 100.00 | 6 bps | −0.3998% | −0.0801% | +0.1117% | 96.2% |
| 100.00 | 12 bps | −0.4597% | −0.1402% | +0.0516% | over 100%, never |

SHORT is symmetric within 0.0004%. These are the economics of the fixed
geometry, not a defect. The test exists so that a change to fills, costs or
partial exits shows up as a changed figure. Whether to filter or reshape scalp
exits on this basis is item A4 in wave C, after measured execution costs.

## Net reward/risk shadow

The PAPER board and terminal compare the **estimated net reward at the
target** with the **estimated net loss at the original stop**, first for the
planned entry and again at the fill. The reference is 1.20 for both directions
and both grades. The comparison cannot reject an entry or change any exit.
The current mark and trailing stop do not replace the original prices.

Run the read-only report on a consistent PAPER snapshot with the intended
cost configuration. Add `--account ID` if there is more than one account.

```bash
python -m learning.paper_vps_audit snapshot.db --rr
```

The full `--sizing` report also includes the same `reward_risk` section.

- For WAVE the candle path ends at `take_profit_1`. If the R-based partial
  level comes first, its share earns `partial_tp_r` and the rest earns the
  R multiple of that final price. The displayed TP2 is outside this path.
  A quantity too small to split can skip the earlier partial.
- For SCALP the continuous target path follows the versioned TP1/TP2 rules
  above. A jump directly to TP2 can produce a different actual result.
  The estimator uses bid/ask and avoids charging entry slippage twice for
  a book-walk fill.
- Both paths model costs on both outcomes. WAVE uses the frozen decision
  spread. An absent spread gives an unknown result. The estimate reserves
  forecast funding charges on the full size, ignores potential credits
  and falls back to the configured funding rate over the tracking horizon
  when a forecast is unavailable. It does not use realized funding, exit
  times or realized partial proceeds to qualify a trade.
- `plan_counts` covers registered plans. `at_fill_counts` covers fills.
  `orders` shows pending and filled trades with their two scenarios.
  `lost_on_price` isolates a crossing below 1.20 after changing entry price
  alone. `at_fill_reasons` separates insufficient target distance, partial
  profit taking, costs and missing inputs. These counts are descriptive.

For example, suppose the initial stop distance is 1% of entry, the fee
and slippage total 7 bps per side, the spread adds no cost and funding is
zero. A WAVE trade closing half at 0.8 R and half at 1.5 R earns 1.15 R
gross. Its net target scenario earns 1.01 R, while its stop scenario loses
1.14 R. The resulting ratio is about 0.886. Under these assumptions,
`minimum_target_r` is 2.216 for the remaining half. This diagnostic never
moves the target and does not estimate the probability of reaching it.

For **realized** payoff, `tracker_net_r` and `funded_net_usdt` separately
divide the average positive outcome by the average absolute negative outcome.
A close after partial profit taking counts by its actual net sign. Flat
observations count toward the mean, missing values are reported separately,
and a missing win or loss group leaves the ratio null. Profit factor uses
totals. `closed_by_fill_verdict` groups the original tracker outcomes and
does not simulate the effect of reallocating capital to other trades.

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

Margin is still released only at the final close (see ACCOUNT_LEDGER.md).

# Replay acceptance checks (P1.1)

`tests/test_p11c_replay_acceptance.py` holds the plan's pass conditions for
P1.1 as tests.

## Future data never changes past decisions

- Live quote path: three positions (a gap through the stop, a win at the second
  target, a partial then breakeven) are run for k steps and stopped, and
  compared with a full run captured after step k. Trades, positions, events
  and the money ledger are identical, and events and ledger rows are only ever
  appended. Two runs of the same quotes and configuration give the same book.
- Bar replay (`execution_replay`): bars after the replay clock, even absurd
  ones, never change the outcome.

## Higher costs on the same fills never improve P&L

- Live path: with fee 10 bps and slippage 6 bps instead of 5 and 2, every
  fill is at the same price, every trade's net R is lower, and the cost at the
  base run's quantities is negative.
- Bar replay: across fee, slippage, spread, impact and funding, `net_pnl_usdt`
  and `utility_r` (P&L over the planned risk) never rise as the cost rises, for
  a win, a gap loss and an expiry.

### Finding: `net_r_after_fill` is not a cost-comparison metric

`net_r_after_fill` divides P&L by the risk measured from the simulated fill
price. A worse fill widens that risk, so a gap loss looks smaller in R: on the
gap test path it goes from −2.39 R at 2 bps slippage to −2.26 R at 100 bps,
while the money loss grows from −5.31 to −7.15 USDT. `regime_evaluation`
reports `average_net_r_after_fill`, `median_net_r_after_fill` and
`profit_factor_r` from it. Compare cost scenarios with `utility_r` or
`net_pnl_usdt`; those metrics are left as they are, since they describe the
trade, and a test records the behaviour.

## When allocation can change

Sizing depends on the expected cost, and a different cost can fund a different
set of positions. `learning.evaluation.cost_attribution.attribute(base, variant)` splits
the change in net P&L between two runs on the same quotes into:

| Part | Meaning |
|---|---|
| `fill_price` | Different fill prices, at the base quantities |
| `cost_at_fixed_quantity` | Different fees, slippage and funding, at the base quantities. Never positive when costs rise |
| `sizing` | Different quantities |
| `selection_only_in_base` / `selection_only_in_variant` | Positions funded in only one run |

The parts add up to the total (`unexplained_usdt` is 0 up to rounding).

Rollback: revert the commit; it adds a read-only module, tests and this note.

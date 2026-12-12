# Stress-loss gate (P1.3a · `stress-loss-gate-v1`)

The paper account's existing limits stay as they are. The plan defaults are 100
USDT, 1% risk per trade, 4% total open risk, 3% same side, 2.2% margin per
trade, a 3% daily realized loss, 10% equity drawdown and 4 losses in a row.
These are operating limits: a gap through a stop can lose more than any of them.

Before a new entry is funded, two more tests run, both from the same equity
snapshot, so nothing already inside equity is counted twice.

| Test | What it checks | Blocks when |
|---|---|---|
| Close now | Equity after the exit fee and slippage on every open position at its mark, against the balance at the start of the UTC day | loss ≥ `max_daily_realized_loss_pct` (`CLOSE_NOW_DAILY_LOSS`) |
| All stops gapped | Each open position's remaining quantity moved from its mark to its stop pushed `stress_stop_gap_bps` further, with exit costs there, plus the new trade's loss at its own gapped stop | drawdown from the peak ≥ `max_equity_drawdown_pct` (`ALL_STOPS_DRAWDOWN`) |

The existing daily breaker counts only closed trades, so open losses could take
the day past the limit before any of them closed. The close-now test covers
that. A part-closed position counts only its remaining quantity.

A refused entry is recorded as `BLOCKED_STRESS_LOSS` (event
`POSITION_BLOCKED_STRESS_LOSS`, with the gate's figures). Its outcome is still
tracked, and the opportunity accounting counts it as refused by account state.
Only new entries pass through the gate. Exits, stops and reductions never do.
Missing marks already block new entries earlier (`BLOCKED_MISSING_MARKS`).

`stress_loss.risk_config_check(config)` lists the risk limits in force, how
they differ from the plan's defaults, and settings that cannot work: a
non-positive or non-finite limit, per-trade risk above the total cap, a
same-side cap above the total cap, a leverage override above the hard maximum.

## Settings

| Env | Default | Meaning |
|---|---|---|
| `PAPER_ACCOUNT_STRESS_LOSS_GATE` | `true` | Rollback: `false` restores the earlier behaviour |
| `PAPER_ACCOUNT_STRESS_STOP_GAP_BPS` | `50` | How far past the stop each stop is assumed to fill |

The gate is also off when `PAPER_ACCOUNT_CIRCUIT_BREAKERS_ENABLED=false`.

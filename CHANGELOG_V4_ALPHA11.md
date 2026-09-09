# Alpha.11 — Execution scenarios

Execution Lab reuses the lifecycle engine through an explicit research-only
argument. Default paper execution, allocation and observed outcomes stay intact.

- Entry uses the next observable open after confirmation; stress adds one full
  bar of latency. This is a scenario assumption, not measured sub-bar latency.
- Adverse price ticks, spread, bounded impact, depth haircut, exchange size
  limits, partial fills, taker fees and gap-stop fills are modeled.
- An entry that has gapped outside its stop/target bracket is rejected under
  the scenario's no-chase rule.
- Entry slippage is included in the price once. Fees and exit slip use total
  exit proceeds; funding is a signed signal-snapshot estimate on full notional.
- Results use fixed planned-risk utility, so changing entry risk cannot hide
  execution losses. Two scenarios are compared only on matched terminal plans.
- Missing/stale/future signal books or exchange rules are coverage gaps, not
  free fills. Post-confirmation audit values and observed PnL are never inputs.
- Reads are bounded to 300 plans by default and at most 512 closed bars per
  plan. Runs in daily maintenance; dashboard reads the cached report.

Commands:

```powershell
python learning_cli.py execution-lab
python learning_cli.py execution-lab --latest
```

Limitations: aggregate signal depth is only a capacity proxy for later fills.
No historical tick book, queue priority or sub-bar latency is reconstructed.
Historical OHLCV proxy samples are excluded. The result is research evidence,
not an estimate of guaranteed executable returns.

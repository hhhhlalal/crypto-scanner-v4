# Opportunity ranking (P1.2b · `opportunity-ranking-v1`)

The two-account replay (`learning/research/economic_portfolio.py`) can now compare
how a branch chooses among opportunities when capital is finite. A branch
policy may add three keys. A policy without them behaves exactly as before.

| Key | Meaning |
|---|---|
| `batch_window_ms` | Hold admitted setups for this long, then decide the batch |
| `max_per_batch` | Take at most this many setups from each batch |
| `rank_by` | `arrival` (current first-come order), a captured field (simple rule), or `expected_incremental_usdt` (candidate) |

## Causality and waiting

- A batch opens with its first setup and closes on the first event that
  arrives at or after its close time. A setup that arrives later starts the
  next batch, so a later arrival never takes an earlier batch's place.
- Setups held in a batch register only when the batch closes. Quotes that
  arrive while they wait cannot fill them, so the wait costs fills and can
  make a signal stale. `selection_policy.wait_ms` reports the wait.
- Scores must be captured with the setup at signal time, in
  `ranking_features`, `metadata` or the event itself. Missing or non-finite
  scores rank last and are counted in `missing_scores`.
- Setups left out are recorded as `ranked_out_by_policy` with their rank. They
  stay in the opportunity accounting and book no money.

## Expected incremental USDT

`expected_incremental_usdt(fill_probability, expected_net_r_if_filled,
risk_usdt)` multiplies the three. The R estimate must already be net of fees,
slippage and funding, as the payoff heads in `learning/economics/payoff.py` are,
so costs are not subtracted again. Do not pass a fill probability that the R
estimate already includes. `per_capital_hour` divides by margin × expected
hold hours when ranking by capital use.

## Comparing rankings fairly

Give both branches the same `batch_window_ms` and `max_per_batch` so only the
ranking differs. `ranking_comparison.same_batching` says whether they match;
when they don't, its note says the difference mixes waiting and capacity with
ranking. The usual comparison is `arrival` against a simple rule against
`expected_incremental_usdt`, each as its own replay against the same baseline.

## Rollback

Revert the commit, or leave the three keys out of the branch policy.

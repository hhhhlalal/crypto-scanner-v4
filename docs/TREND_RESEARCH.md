# Trend and carry research (`trend-research`)

Research only. Nothing here places orders or reads keys.

## Where the ideas come from

Reviewed on 2026-12-12 (code read, nothing installed or run):

| Repository | License | Used for |
|---|---|---|
| LineGM/catching_crypto_trends | MIT | Spec of the Donchian "Combo" model from Zarattini, Pagani and Barbon, *Catching Crypto Trends* (close-based channels, midpoint trailing stop that only rises, 90-day vol target 25%, 2x cap, 20% relative no-trade band). Re-implemented from the description; no code copied. |
| ABouns/crypto-systematic-backtest | none stated | Idea only: deflated Sharpe for the in-sample pick, and the finding that plain funding carry dies at 10 bps per turnover, which motivated the rank hysteresis in `carry_band`. |
| eslazarev/purged-cross-validation | MIT | Cross-check of the Probabilistic and Deflated Sharpe formulas (Bailey and Lopez de Prado 2012, 2014). Written from the papers. |
| EthanMartinez11/catching-crypto-trends, ryaniamfs/Crypto-Stat-Arb, byttrade-org/free-crypto-trading-bot, koriyoshi2041/momentum-backtest, PietroC21/Crypto-PerpetualFutures, FaiyazEnayet/toxicflow, gautierpetit/meta-labeling-alpha-filter | various | Read, not used: no license, a restrictive license, stock data, spot or other venues needed, or (toxicflow) order-flow toxicity that showed no stable edge in its own tests. |

## Families

- `donchian`: average of Donchian submodels (`5..360` days or `5..90` days), long only or long/short, optional BTC above its 200-day average filter for longs.
- `tsmom_vol`: sign of the N-day return, inverse-volatility sized, same band and filter.
- `carry_band`: short the k highest trailing-funding coins, long the k lowest; enter in the top k, leave outside the top 2k.

Each family's parameters are chosen by in-sample Sharpe only. The Deflated Sharpe ratio counts every trial run on this data, earlier rule research included (`--prior-trials`).

## Honesty checks

- `tradable_panel`: data.binance.vision keeps writing flat zero-volume klines for some settled contracts (FTM, FTT, WAVES after June 2025). Such bars, and bars without archived funding, are not held.
- Unknown funding (R1a, version 6): a held coin's bar with unknown funding is kept as pending and makes the family `PENDING_DATA`; a coin not held never removes a bar. See docs/PAPER_FILLS.md. The tables below were computed before this change.
- R1a review (version 7): measured inside the same data-coverage window as rule research; a check no funding value can change makes a family `NO_GO` even with pending funding; missing bars are reported; rows out of order raise. See docs/PAPER_FILLS.md.
- R1b-1 (version 8): funding comes from `load_panel` with the contract's schedule (funding-schedule-v1), the same rule as labels and the paper ledger; a disputed settlement is unknown and listed in `funding_conflicts`. See docs/PAPER_FILLS.md.
- R1b-2 (version 9): a bar's holdings, turnover and cost read no later price; a held coin with no later close leaves its bars unknown and, in sample, blocks the parameter choice (`in_sample_exit_prices_known`), so the family reads `PENDING_DATA`. See docs/PAPER_FILLS.md.
- `--universe-top N`: each month, the N coins with the highest trailing 30-day median dollar volume among a candidate list that includes delisted coins (LUNA, FTT, SRM, MATIC, FTM, WAVES and others). A fixed basket of today's listings flatters long trend rules.
- Report shows results at double costs and with trades one day late.

GO needs: at least 365 OOS days, OOS Sharpe >= 0.5, bootstrap lower bound of the daily mean above zero, in-sample deflated Sharpe >= 0.95, positive Sharpe in two thirds of OOS years and positive Sharpe at double costs. These were fixed before the first run.

## Results, 2026-12-12

In-sample 2021-01-01 to 2023-12-31, out of sample 2024-01-01 to the last archived funding (Nov 2026). Fees 5 bps, slippage 2 bps per side, real funding.

Fixed basket of the 20 default coins (survivors), 51 trials counted:

| Rule | IS Sharpe | IS deflated SR | OOS Sharpe | OOS max DD % | 2x costs | 1 day late | Verdict |
|---|---|---|---|---|---|---|---|
| hold | 0.97 | 0.45 | 0.06 | -74.1 | 0.06 | 0.06 | benchmark |
| donchian (5..90, long, BTC filter) | 1.45 | 0.75 | 0.72 | -9.7 | 0.67 | 0.45 | NO_GO |
| tsmom_vol (20d, long, BTC filter) | 1.31 | 0.67 | 0.88 | -14.6 | 0.82 | 0.59 | NO_GO |
| carry_band (3d, k=2) | 1.51 | 0.80 | -0.43 | -53.5 | -0.80 | -0.18 | NO_GO |

Point-in-time top 20 of 60 candidates (delisted coins included), 77 trials counted:

| Rule | IS Sharpe | IS deflated SR | OOS Sharpe | OOS max DD % | 2x costs | 1 day late | Verdict |
|---|---|---|---|---|---|---|---|
| hold | 0.62 | 0.49 | -0.14 | -79.2 | -0.15 | -0.14 | benchmark |
| donchian (5..90, long, BTC filter) | 1.26 | 0.86 | 0.41 | -9.1 | 0.36 | 0.13 | NO_GO |
| tsmom_vol (120d, long, BTC filter) | 1.13 | 0.80 | -0.04 | -16.1 | -0.06 | -0.19 | NO_GO |
| carry_band (3d, k=2) | 1.08 | 0.79 | 0.33 | -53.9 | 0.03 | 0.58 | NO_GO |

Reading:

- On today's survivors, long-only trend looks good out of sample, but most of it goes away once delisted coins can enter the universe, and a one-day delay costs about a third of the Sharpe.
- No family passes the deflated Sharpe gate; the best of 51 to 77 tries is what luck alone tends to produce.
- In the point-in-time universe every `carry_band` variant was positive in and out of sample (OOS Sharpe 0.33 to 1.81), mostly from price moves rather than funding, but the in-sample pick was the weakest variant and the fixed basket disagrees. Choosing a variant now would use the out-of-sample period; only a forward paper trial with parameters frozen in advance can judge it.

Reproduce:

```bash
python learning_cli.py collect-vision --symbols "$SYMBOLS" --timeframes 1d --since 2020-01-01
python learning_cli.py trend-research --symbols "$SYMBOLS" --universe-top 20 \
  --split 2024-01-01 --measure-from 2021-01-01 --prior-trials 51 --markdown trend.md
```

## Selection cutoff (P0.2, rule-portfolio v2 / trend-research v2)

A row's return runs from its close to the next existing close. Parameter
selection (rule-portfolio and trend-research) now keeps only rows whose outcome
was known before the split: the last in-sample row, whose return ends at the
first out-of-sample close, is embargoed. Missing bars are handled by using the
next existing timestamp, and every symbol on the same timestamp shares one cutoff.

- `selection_slice(result, close_index, split_ms=..., start_ms=...)` in
  `learning/research/rule_portfolio.py` is the one place this rule lives.
- `rule-paper report` cuts its backtest reference at the trial's first recorded
  forward decision (`first_decision_ms`), and writes the window into
  `reference.window`.
- Summaries now carry both `arithmetic_annualized_return_pct` (mean x bars per
  year, the old `annualized_return_pct`, kept for compatibility) and `cagr_pct`
  (compounded). Read `cagr_pct` for money; the arithmetic figure can be positive
  while the account shrinks.

Reports from v1 chose parameters with one out-of-sample close and are reference
only. Rollback: revert the commit; no stored data changes.

## Shared account and BTC filter (P0.4b, trend-research v4)

- `apply_band` drifts every leg on one shared account:
  `w_j (1 + r_j) / (1 + sum_k w_k r_k)`, the same accounting `simulate` uses
  for turnover. Before, each leg used its own denominator, so two coins at 50%
  that both rose 10% became 52.381% each (104.762% in total) and paid 4.762%
  turnover for nothing (review case C8). Now they stay at 50/50 with zero
  turnover.
- `btc_sma` needs a contract whose base is exactly BTC. Without one the
  parameters are skipped with reason `btc_filter_needs_btc`; a family with no
  parameters left is `INSUFFICIENT_DATA`, never GO and never the unfiltered rule.
  A BTC history shorter than the average window, or a missing BTC close, blocks
  longs for that bar.
- With P0.3, blank bars from `tradable_panel` inside a contract's history are
  gaps held through at the last price, not exits decided from the future gap. A
  held contract that stops for good (delisted, zero-volume archive) has no exit
  price, which fails `oos_exit_prices_known`. With a sourced settlement in
  `contract_settlements` (v5, see `docs/PAPER_FILLS.md`) it exits at the
  settlement price; without one the report also shows `unknown_exit_adverse`.

Reports from v3 and earlier are reference only. Rollback: revert; no stored data changes.

## Period and cutoff (R1b-3, trend-research v10)

`trend-research` takes `--end YYYY-MM-DD` like `rule-research`, and its report
has the same `measurement` block: requested and measured period, what was left
out, missing bars, unsettled funding and blockers. A missing bar, or a cut at
the funding archive that no `--end` states, keeps every family from `GO`. The
bars `tradable_panel` blanks for unknown funding count as the funding tail,
not as missing bars. Details in `docs/PAPER_FILLS.md`, section R1b-3.


## Gaps inside the period and report notes (R1b-3, trend-research v9)

- A held coin with no price at the end of a bar inside the period is held at
  its last price as before (P0.3), but it now fails `oos_prices_known` and the
  family reads `PENDING_DATA` with `pending_reasons` `held_price_missing`, not
  `GO`. This includes a zero-volume bar that `tradable_panel` blanks inside a
  held coin's history. A gap on a coin not held changes nothing.
- An early `NO_GO` (`oos_bars`, `oos_exit_prices_known`) still lists what waits
  in `pending_reasons`, and the Markdown verdict names both, e.g.
  `NO_GO (too few out-of-sample bars; 1 bar waits for funding)`. No funding cap
  is assumed for a pending bar.
- Markdown cells computed on the known part (`net_basis` `known_part`) carry
  `*`, explained under the table.

Details and the test cases: `docs/PAPER_FILLS.md`, section R1b-3 (2/3).
Reports from v8 differ only where a held coin had a price gap inside the period,
or in Markdown wording. Rollback: revert; no stored data changes.

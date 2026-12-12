# Single-entry scalp update — 2026-09-27

## Changes

- Removed DCA/pyramiding from signal plans, automatic matching, UI and CLI.
- The retired DCA command rejects requests; legacy DB columns are retained for history. Legacy AI fields accept only `NONE` and zero and cannot activate scale-ins.
- Entries require confirmed scalp signals and an executable bid/ask within the retest zone. A mark price cannot fill a paper order.
- Quotes older than 2 seconds, too far in the future (250 ms clock tolerance), before setup creation, duplicated or out of order cannot change trade state.
- TP1 only closes the configured fraction once; the runner waits for TP2, stop or time exit. Realized partial R uses the executed price and survives restart.
- Position sizing reserves fees, slippage and estimated funding inside the 1% risk budget. LIMITED_RETRY applies a 0.5 multiplier. Portfolio risk totals include cost reserves.
- Missing tracker persistence rejects an order. Missing AI price/risk input cannot generate synthetic orders.

## Runtime

Use the existing dashboard (`python agent_web_app.py`) or scanner (`python main.py`). Both start a separate executable-quote worker when live prices are enabled. The worker listens to Binance USD-M `bookTicker` using `wss://fstream.binance.com/public/stream`, separately from the mark-price display stream. Testnet does not consume production prices.

Suggested environment:

```dotenv
TRADING_MODE=SCALP_ONLY
SCALP_MAX_SYMBOLS=10
SCALP_MAX_SPREAD_BPS=10
EXECUTION_QUOTE_MAX_AGE_MS=2000
```

`HYBRID` remains the default and registers both swing setups and scanner scalp signals in `paper_trades` (swing first in each cycle; `HYBRID_REGISTER_SCALP=false` restores the old behaviour where HYBRID only logged scalp signals as `not_registered`); `SWING_ONLY` disables new scalp scans/entries. SCALP_ONLY bypasses swing scoring, sentiment/news, the chart observatory and scheduled learning maintenance in the scanner loop. Pending entries outside the selected mode are not evaluated, including by candle workers; review pending setups before switching back. Existing positions retain exit management. A one-shot scan registers setups; keep the dashboard or continuous scanner running for live matching.

The matcher uses a bounded FIFO, without collapsing intermediate prices, and batches worker-thread dispatch. SQLite persists state transitions, so this is not a claim of sub-millisecond execution. The API `GET /api/scalp_status` includes `execution_metrics`: receive age, queue wait, matching time and exchange-event-to-commit p50/p95/p99, rejection count and backpressure count. Measure these on the deployment VPS before setting latency targets. When quotes are unavailable, no synthetic fills are produced; price gaps can cause losses beyond the planned stop budget.

Do not run the same experiment against multiple databases and combine its results as independent samples. Running scanner and dashboard against one database is idempotent at quote and portfolio allocation boundaries, but a single market-data process is preferable for load.

## Replay and forward evaluation

```bash
python -m learning.scalp_replay --events examples/scalp_replay.jsonl --database data/scalp-replay.db
python -m learning.scalp_replay --report-only --database data/learning.db
```

Replay requires a new output database and arrival-ordered JSONL. `received_ms` is the replay clock; exchange `event_ms` and update IDs are preserved, including delayed quotes. Setup rows include `confirmed`, `symbol` and the plan. Quote rows include bid/ask and timestamps. The example is synthetic and only verifies mechanics.

The forward report isolates `scalp-single-entry-v1` / `bid-ask-single-entry-v1`, reports fills, closed trades, net R and costs, and counts legacy DCA trades separately. Its sample gate is 200 closed trades and 14 observation days; passing that gate does not prove profitability or promote a model. Closed-candle feedback excludes tick execution to avoid mixing incompatible labels.

## Next validation gates

1. Run forward paper on 5–10 liquid symbols for 2–4 weeks. Record spread, reject rates, latency and outages alongside net results.
2. Replay actual recorded bid/ask events and setup arrival times; compare fills and balances across repeated runs/restarts. Full production tick capture/retention is a follow-up, not enabled by this update.
3. Stress fees/slippage and compare performance by regime, symbol and time period. Use an untouched forward period before choosing a strategy.
4. Profile SQLite and queue pressure; move ledger state into memory only with durable ordered recovery and reconciliation tests. Keep LLM and training outside tick processing.
5. Consider a PWA/desktop client after the engine passes the above gates. No native APK/Windows packaging is included.

## Verification

Local Python 3.12: full suite reached 629 passed / 66 subtests, with one existing Linux process test failing because this execution environment cannot resolve the child PID in `/proc`. The unchanged baseline reproduces `/proc` failures. After final exchange/mode isolation fixes, the focused suite passed 120 tests / 4 subtests. Dashboard JavaScript: 8 tests passed. Regression coverage includes stale/duplicate/late quotes, both trade sides, no scale-ins, partial TP/restart, all-in risk, half-risk retry, fail-closed commands, FIFO tick handling, SCALP_ONLY and deterministic replay. GitHub CI remains the cross-platform verification gate.

Official stream reference: https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice

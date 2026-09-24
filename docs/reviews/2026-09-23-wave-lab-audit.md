# Wave Tracker / Web Lab: logic audit

Reviewed upstream `43817f4e4e8f0819a3e31ddeef726e64b58ab8ed` and its integration with ScannerCore, learning coordinator, paper tracker and portfolio. This is a focused review of the new update, not proof that every historical algorithm or strategy is profitable.

## Confirmed defects and corrections

| Severity | Finding | Correction / evidence |
|---|---|---|
| P0 | `main.py` evaluates `Optional[List[str]]` without importing those names. `--version` exits before the fault. | Import error reproduced during test collection; import fixed and real main integration tests run. Preserve no-argument scanner compatibility. |
| P1 | Agent selected DB differs from default ScannerCore DB. Constructor capital is not reflected in its ledger. | Inject LearningConfig; reuse coordinator store, tracker, portfolio and feedback engine. Initialize/read the persisted capital. |
| P1 | Each scan/trade can overwrite initial and realized balance while prior positions/events remain. | Explicit capital endpoint; atomic pristine-account-only update, idempotent same-capital restart, reject changes after history or PNL. Main CLI uses the same guard. No destructive reset route. |
| P1 | Scan and trade both invoke recording/execution; a plan can be shown even when rejected by final gates. | Preview skips liquidity recording, recovery and learning/paper recording. Only the final actionable shortlist appears as setups. Trade explicitly enables recording. |
| P1 | Concurrent HTTP actions share mutable scanner caches and account state; PNL GET synchronizes the ledger. | Single operation lock per app (409 on overlap), read-only PNL GET, synchronous DB reporting in worker threads, close resources on the aiohttp event loop. |
| P2 | UI silently substitutes 100 for zero balance; return, margin, win/loss and drawdown fields do not match actual schema. Position USDT PNL is always zero. | Correct field mapping and null handling. Missing allocation PNL remains unknown. Waiting setup distance/remaining bars use tracker fields. Node regression test covers zero equity and portfolio KPIs. |
| P2 | Position preview ignores account losses, available margin and cost; rounds leverage down, potentially requiring more margin than capital. | Use current risk equity, remaining total risk, configured margin limit, fee/slippage estimate and leverage cap. Snapshot once per scan. Clearly label as estimate, not approved execution size. |
| P2 | TP status overrides negative net-R; a stop exit near SL is labelled stop hunt without post-exit price evidence. Learning output promises improvement regardless of results. | Classify using net-R and report descriptive evidence; do not assert causal stop-hunt/trailing diagnoses. Report actual maintenance status without promising improvement. |
| P2 | `--watch` alone repeatedly does nothing; malformed/empty API payloads can silently launch default scans. | Watch defaults to preview scan; validate interval, finite positive capital, symbols, JSON object and bounded limits before execution. |

## Usage and compatibility

- `python agent_wave_tracker.py --symbols BTC,ETH --scan`: preview only.
- `python agent_wave_tracker.py --symbols BTC,ETH --auto-trade`: explicit paper recording/execution using existing causal tracker and gates.
- `python agent_wave_tracker.py --database data/lab/learning.db --capital 250 --scan`: selected DB shared by all agent writers. Do not run another writer against the same DB simultaneously.
- `--capital` configures **initial capital only**, never deposits/resets historical accounts. Use another DB for a fresh experiment. Specifying the existing initial value preserves accumulated PNL.
- `/api/scan` and `/api/trade` no longer accept `capital`; use `/api/capital` explicitly before an account has trading history. UI updated accordingly.
- `/api/pnl` reads persisted state; it does not advance trades. Trade/scanner operations must run to advance the paper lifecycle.
- A scan still initializes schema/account at agent startup; “preview” describes the scan operation, not a read-only SQLite connection for the entire app.
- Preview skips new liquidity persistence observations, so it can differ from an execution scan. Neither a preview nor a request to execute guarantees a fill.
- Custom-DB feedback may resolve local labels, but automated maintenance is blocked until isolated model publication paths are configured. This prevents experimental DBs from publishing over shared production models. Default configured DB retains existing training governance.
- Single-flight locking is per web process, not a distributed lock across CLI/main/other web workers. Keep one paper writer per DB. The web app remains intended for localhost; no remote authentication system was added.

## Limits and optimization priorities

1. **One authoritative execution-size preview.** The actual portfolio also applies per-symbol leverage, lot/min-notional rules, depth, same-side risk, correlations and circuit breakers. Extract a pure shared sizing function and expose rejected/scaled reasons instead of maintaining a second estimate. Current preview includes estimated fees/slippage but cannot guarantee funding or gap losses; portfolio risk gates still use their documented risk-at-stop semantics.
2. **Separate experimental storage and model registries end-to-end.** Introduce an explicit runtime context containing DB, account and every model publication path. Then permit custom-DB training with replay/evaluation gates. Do not globally monkeypatch config singletons.
3. **Measure SQLite contention before increasing waits.** The new 60-second busy timeout can delay operations; it does not fix competing writers. Record lock wait/transaction duration, use short transactions and one execution writer, cache read snapshots by data revision.
4. **Measure the scan funnel.** Track data-valid → preliminary plan → final gates → waiting → fill → net outcome, with rejection reasons and timings. Optimize demonstrated latency and data gaps without lowering strategy gates simply to create more trades.
5. **Evaluate hypotheses, not single-trade explanations.** Use causal replay, fees/funding, purged walk-forward splits and a reserved holdout to compare exit policies. Avoid treating MFE as an executable trailing-stop counterfactual.
6. **Company router capability gap.** `.agents/scripts/model_router.py` only loads and prints configured mappings/status. It does not dispatch provider requests, meter costs, reserve concurrent budgets, or run model evaluations. The configuration disables external dispatch. Implement adapters + task queue + measured token/cost ledger + budget reservation before describing this as a working multi-model company. No API calls or billing changes were introduced by this audit.

## Validation boundary

Regression tests cover account preservation, invalid numbers, DB sharing, preview vs execution, rejected plans, concurrent API operations, read-only PNL, custom-DB training protection and correct UI accounting. Full `tests/` and existing JavaScript checks are run; `.agents` toolkit workflows are not claimed to be end-to-end tested. Only temporary test databases and mocked market calls are used; no user production DB, live order, notification, or real VPS run is required.

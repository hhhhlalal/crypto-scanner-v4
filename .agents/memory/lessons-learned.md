---
type: knowledge
created: 2026-09-24
updated: 2026-09-24
status: verified
---

# Verified Lessons Learned & Root Cause Registry

This document records technical defects, their verified root causes, and proven patterns. Every lesson is grounded in real execution evidence.

---

### [LL-001] UnicodeDecodeError during Repo-Wide AST / Python File Traversal
*   **Version / Context**: Crypto Scanner v4 (Alpha.22.1) — `tests/test_config_package.py`.
*   **Trigger**: Running `pytest` when a virtual environment (`.venv`) is located in the repository root.
*   **Root Cause**: `Path(ROOT).rglob('*.py')` traverses all files recursively. Third-party packages inside `.venv` may contain non-UTF-8 files (e.g. test files encoded in Big-5 or Shift-JIS). Calling `path.read_text(encoding='utf-8')` fails with `UnicodeDecodeError`.
*   **Verified Solution**:
    1. Filter out virtual environment and hidden folders before reading:
       ```python
       rel_parts = path.relative_to(ROOT).parts
       if any(p.startswith('.') or p in {'build', 'dist', '__pycache__', 'venv'} for p in rel_parts):
           continue
       ```
    2. Add defensive exception handling: `try ... except UnicodeDecodeError: continue`.
*   **Verification Status**: PASSED (All 7/7 tests in `test_config_package.py` pass cleanly in 5.32s).

---

### [LL-002] SQLite Concurrency & `OperationalError: database is locked`
*   **Version / Context**: Crypto Scanner v4 — `learning/store.py` & `main.py`.
*   **Trigger**: Background coroutines (`live_prices`, `Paper intrabar monitor`, `ScannerCore`) writing to SQLite concurrently.
*   **Root Cause**: While SQLite WAL mode allows concurrent readers, it only supports **one active writer** at any given instant. When a write transaction holds the lock, other writers fail with `SQLITE_BUSY` or `database is locked` if SQLite's internal busy timeout is not configured.
*   **Verified Solution**:
    1. Set `PRAGMA busy_timeout = 60000` inside `LearningStore._connect()`.
    2. Increase Python `connect(..., timeout=60)` from 30s to 60s.
    3. In polling loops, catch `sqlite3.OperationalError` specifically, log a clean warning, and allow the loop to retry on the next interval rather than dumping a raw traceback error.
*   **Verification Status**: PASSED (Verified in `main.py` and `store.py`).

---

### [LL-003] Windows Console UnicodeEncodeError on Emoji & Special Characters
*   **Version / Context**: Windows execution of CLI scripts (`check_environment.py`, `model_router.py`).
*   **Trigger**: Printing emojis (`✅`, `❌`) or em-dashes (`—`) to `sys.stdout` on Windows consoles using legacy OEM codepages (`cp932`, `cp1252`, `cp437`).
*   **Root Cause**: The default Windows console encoder cannot encode characters outside the active code page, raising `UnicodeEncodeError`.
*   **Verified Solution**: Add stdout/stderr reconfiguration at the top of executable scripts:
    ```python
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ```
*   **Verification Status**: PASSED (`check_environment.py` and `model_router.py` exit with code 0).

---

### [LL-004] aiohttp Deprecation Warning for Returned HTTPExceptions
*   **Version / Context**: `app_dashboard/web.py` — `_error_middleware`.
*   **Trigger**: Returning `web.HTTPException` instances from middleware (`return exc`).
*   **Root Cause**: aiohttp 3.x+ deprecated returning exception objects directly as responses (Issue #2415).
*   **Verified Solution**: Use `raise` directly:
    ```python
    except web.HTTPException:
        raise
    ```
*   **Verification Status**: PASSED (0 warnings in `test_training_dashboard_web.py`).

---

### [LL-005] Subprocess CLI Regression Testing with Output Encoding
*   **Version / Context**: Crypto Scanner v4 — `tests/test_smoke_cli.py`.
*   **Trigger**: Testing CLI scripts (`check_environment.py`, `main.py --version`) in automated test suites on Windows.
*   **Root Cause**: Calling `subprocess.run(..., text=True)` without explicit `encoding="utf-8"` and `errors="replace"` can raise `UnicodeDecodeError` in the test runner if script output contains unicode characters under non-UTF8 console environments.
*   **Verified Solution**: Always specify `encoding="utf-8", errors="replace"` in `subprocess.run(...)` assertions.
*   **Verification Status**: PASSED (3/3 tests in `tests/test_smoke_cli.py` pass in 3.95s).

---

### [LL-006] Python Argparse Attribute Name Conversion
*   **Version / Context**: `agent_wave_tracker.py` CLI parser.
*   **Trigger**: Accessing `args.auto-trade` or `args.report-pnl` after `parser.add_argument("--auto-trade")`.
*   **Root Cause**: In Python syntax, hyphen is the minus operator. Argparse automatically maps hyphenated flags to underscore attributes (e.g. `args.auto_trade`, `args.report_pnl`). Writing `args.auto-trade` causes `AttributeError` or subtraction error.
*   **Verified Solution**: Always use underscores when referencing flags from parsed namespace: `args.auto_trade`, `args.report_pnl`, `args.analyze_errors`.
*   **Verification Status**: PASSED (Verified in CLI invocation of `agent_wave_tracker.py`).

---

### [LL-007] Defensive None Handling in Trade Post-Mortems
*   **Version / Context**: `agent_wave_tracker.py` — `analyze_trade_errors`.
*   **Trigger**: Formatting string `{exit_p:g}` on trades with status `NO_FILL_EXPIRED` or unfinished orders.
*   **Root Cause**: If an order expired before being filled, `exit_price` is `None`. Directly using float format specifiers like `{exit_p:g}` raises `TypeError: unsupported format string passed to NoneType.__format__`.
*   **Verified Solution**: Check for `None` before formatting:
    `exit_disp = f"{exit_p:g}" if exit_p is not None else "N/A"`.
*   **Verification Status**: PASSED (Verified across 10 closed and expired trade records).

---

### [LL-008] Paper Portfolio Trusted Exit Statuses & Live-Price Settlement
*   **Version / Context**: Crypto Scanner v4 — `learning/paper_trade_tracker.py`, `learning/paper_portfolio.py`, `learning/feedback.py`.
*   **Trigger**: Real-time tick matching exiting positions via custom status strings (e.g. `TAKE_PROFIT_2`, `STOP_LOSS`).
*   **Root Cause**: `PaperPortfolio._settle()` checks whether `trade["status"] in TRUSTED_EXIT_STATUSES`. The canonical set in `paper_portfolio.py` strictly recognizes:
    `frozenset({"TP1", "SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL", "TIME_STOP", "TIME_STOP_AFTER_PARTIAL", "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL"})`.
    Any non-conforming status causes `allocation_status = 'VOID_UNTRUSTED_OUTCOME'`, preventing PnL credit to `paper_accounts.realized_balance_usdt` and preventing `FeedbackEngine` from resolving trade outcomes for self-learning.
*   **Verified Solution**: Standardize all live-price exit transitions to the trusted nomenclature:
    - Take Profit (partial or full): `TP1` (or `PARTIAL_TP` event with `PARTIAL_OPEN` state).
    - Stop Loss: `SL` (or `SL_AFTER_PARTIAL` if partial TP was taken).
    - Break-Even: `BREAKEVEN` (or `BREAKEVEN_AFTER_PARTIAL` if partial TP was taken).
### [LL-009] Safe Dollar-Cost Averaging (DCA) vs Blind Martingale in Autonomous Execution
*   **Version / Context**: Crypto Scanner v4 — `scalp_engine.py`, `learning/paper_trade_tracker.py`.
*   **Trigger**: Automated position scale-in during drawdowns.
*   **Root Cause**: Naive retail Martingale (unbounded double-down averaging into free-falling assets) inevitably causes catastrophic liquidation when high-momentum impulse waves breach key structural supports.
*   **Verified Solution**: Enforce institutional Prop Firm risk governance:
    1. **Bounded Pullback Scale-In**: Only allowed within `[-0.2R, -0.6R]` while price strictly stays above the initial `active_stop`. If the initial stop is breached, DCA is strictly prohibited.
    2. **Trend Pyramiding**: Only permitted when running in profit (`cur_r >= +0.5R`) with the stop loss automatically trailed to breakeven (`new_stop = max(stop_loss, entry)` for LONG).
    3. **Hard Bounds**: Volume multiplier fixed at `0.5x`, `dca_max_steps = 2`, and total risk multiplier <= 2.0% equity.
    4. **Scope Isolation**: Limit DCA execution strictly to `strategy_type == 'SCALP'`, preventing unintended scale-ins on swing/wave positions.
*   **Verification Status**: PASSED (Verified across bounded pullback, breach rejection, trend pyramiding, and unit tests in `tests/test_auto_scalp_dca.py`).

---

### [LL-010] Fast Telemetry & Control Endpoints in Mutex-Protected Async Servers
*   **Version / Context**: `agent_web/server.py` — `operation_guard` middleware.
*   **Trigger**: Background auto-scalp polling or user clicking toggle switch while a multi-symbol scan cycle holds the execution lock.
*   **Root Cause**: When long-running scan or TA jobs acquire the global `operation_lock`, fast polling endpoints (`/api/scalp_status`, `/api/live_prices`) and user control endpoints (`/api/auto_scalp/toggle`) get blocked or return `409 busy`, causing unresponsive UI components.
*   **Verified Solution**: Explicitly exempt read-only status and in-memory state toggle endpoints from the mutex lock in `operation_guard`, allowing the frontend to poll status and users to halt/start automation instantaneously without waiting for scanner locks.
*   **Verification Status**: PASSED (Verified in `tests/test_agent_web_app.py` and `tests/test_auto_scalp_dca.py`).

---

### [LL-011] Funding Entry Adjustment Must Shift SL/TP Together to Preserve Risk Geometry
*   **Version / Context**: Crypto Scanner v4 — `predictor_model.py`, `apply_funding_to_trade_plan`.
*   **Trigger**: Funding cost dịch entry limit về mép có lợi (LONG: entry giảm, SHORT: entry tăng).
*   **Root Cause**: Khi chỉ dịch `plan.entry` mà giữ nguyên `stop_loss` và `take_profit_*`, khoảng cách `entry - SL` thu hẹp giả tạo → `risk_reward` được tính lại trên risk nhỏ hơn thực tế cấu trúc giá, khiến R:R hiển thị lạc quan hơn thực tế.
*   **Verified Solution**: Dịch `stop_loss`, `take_profit_1`, `take_profit_2` cùng khoảng adjustment. Thêm sanity check: nếu SL/TP bị vi phạm thứ tự sau khi dịch, rollback toàn bộ adjustment.
*   **Verification Status**: PASSED (637/637 tests pass, 0 regression).

---

### [LL-012] Dead `votes` Variable in `score_derivatives` — Use Descriptive Boolean
*   **Version / Context**: Crypto Scanner v4 — `predictor_model.py`, `score_derivatives`.
*   **Trigger**: Code review phát hiện biến `votes` được tăng 4 lần nhưng chỉ sử dụng 1 lần tại guard `if votes == 0`.
*   **Root Cause**: Counter pattern gây nhầm lẫn rằng giá trị `votes` tham gia weighted scoring, trong khi thực tế chỉ kiểm tra "có dữ liệu hay không". Dead code gây confusion cho maintainer.
*   **Verified Solution**: Thay `votes` bằng `has_data: bool`, semantically chính xác với intent thực tế.
*   **Verification Status**: PASSED (637/637 tests pass, 0 regression).

---

### [LL-013] Walrus Operator Side-Effects in List Comprehensions Are Fragile
*   **Version / Context**: Crypto Scanner v4 — `core/event_bus.py`, `EventBus.unsubscribe`.
*   **Trigger**: Code review phát hiện walrus operator `:=` bên trong list comprehension dùng side-effect để đánh dấu "đã xóa 1 phần tử".
*   **Root Cause**: Dựa vào thứ tự đánh giá short-circuit của CPython cho side-effect bên trong comprehension. Hành vi đúng nhưng khó đọc, khó debug, và không đảm bảo across Python implementations. Vi phạm nguyên tắc "no side effects in comprehensions".
*   **Verified Solution**: Thay bằng explicit `for/enumerate` loop + `list.pop(i)` + `return True`. Code rõ ràng hơn, chính xác hơn, dễ bảo trì.
*   **Verification Status**: PASSED (637/637 tests pass, 0 regression).

---

### [LL-014] Sequential `await` in Loop for Independent Tasks Wastes Thread Pool
*   **Version / Context**: Crypto Scanner v4 — `scanner_core.py`, `run_cycle` step 4 scoring.
*   **Trigger**: Performance profiling cho thấy scan cycle 200+ symbols mất ~60s, phần lớn thời gian nằm ở scoring loop.
*   **Root Cause**: `for symbol in symbols: await asyncio.to_thread(...)` — mỗi symbol được scoring tuần tự. Tuy `to_thread` chạy trong thread pool, nhưng `await` buộc symbol N+1 phải chờ N hoàn thành, khiến thread pool chỉ sử dụng 1 worker tại mọi thời điểm.
*   **Verified Solution**: Thu thập tất cả jobs vào list, dùng `asyncio.gather(*jobs, return_exceptions=True)` để chạy song song. Error handling per-symbol qua `isinstance(outcome, Exception)` check.
*   **Verification Status**: PASSED (637/637 tests pass, 0 regression).


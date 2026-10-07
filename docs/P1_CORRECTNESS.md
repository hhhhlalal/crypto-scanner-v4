# Alpha.25 — P1 correctness

Base: `af9563ea6de1018684a4d9e8ceba640a93c0b52a` (main, PR #42).
Phạm vi: sửa tính đúng đắn trước khi nâng chiến lược; vẫn paper/read-only, single-entry, không DCA.

## Thay đổi

| Nhóm | Sửa lỗi | Hành vi mới |
|---|---|---|
| AI review | Sai thuộc tính ScoreResult, sai cấu trúc portfolio, SKIP vẫn được giữ và AI sửa giá không tái kiểm tra | Dùng TradePlan/TA thật; `shadow` mặc định, `veto` chỉ được loại setup; giữ nguyên giá và sizing. Exposure tính từ notional/equity, khác loss-at-stop. Drawdown chuyển sang độ lớn dương. Timeout 8 giây mỗi review. |
| ML validation | Calibration dùng nhãn của chính test fold | Mỗi fold có train/calibration/test riêng và purge; loại nhãn chưa khả dụng trước ranh giới. Dataset cung cấp label availability tại thời điểm nến outcome đóng. |
| Feature snapshot | Enrichment ghi đè đầu vào direction model sau khi dự đoán | `ml_features` giữ snapshot direction; `setup_features` dùng cho economic/paper. |
| Taker flow | Một vài trades bị gọi nhầm là CVD 1 giờ | Binance aggregate theo period, chỉ dùng đủ bucket đã đóng, liên tiếp và còn mới; lưu cửa sổ/quality. Chỉ gọi CVD 1 giờ nếu cửa sổ đúng 3.600.000 ms. |
| Partial PnL | Dùng mức TP dự kiến thay cho khớp thực tế | Dùng partial_realized_r; fallback giá partial, cuối cùng mới dùng mức kế hoạch cho bản ghi cũ. Áp dụng equity, portfolio và tracker board. |
| Giá equity | Live mark không timestamp hoặc quá hạn vẫn được tin cậy | Live TTL theo LIVE_PRICES; fallback nến đã đóng. Mark cũ/thiếu được gắn cờ, không tăng high-water mark; AI veto từ chối portfolio thiếu mark. Dashboard và tài khoản dùng chung mốc thời gian. |
| Model load | Backtest ép vector hệ số thành float và chỉ load một model | Backtest dùng cùng bundle ensemble/legacy; từ chối calibration không khớp số head. Sửa cờ dependency của offline trainer. |
| RSI | Chuỗi giá phẳng trả RSI 100 | RSI 50 sau warmup, tăng một chiều vẫn 100, giảm một chiều vẫn 0. |

## Cấu hình và dữ liệu

- `AI_REVIEW_MODE=shadow` mặc định: đánh giá/ghi metadata `ai_scanner_review_v1`, không tác động chọn lệnh. `veto`: SKIP, WAIT, ngược hướng, lỗi hoặc timeout đều loại setup. Luồng này áp dụng swing/hybrid; SCALP_ONLY chưa đi qua review này.
- `AI_BRAIN_ENABLED=false` tắt review nếu không cần chi phí/độ trễ AI. Shadow vẫn chờ review tối đa 8 giây; chưa phải xử lý ngoài đường quyết định.
- `TAKER_FLOW_PERIOD=15m`, `TAKER_FLOW_LIMIT=4`: 4 bucket đóng tương đương 1 giờ. Giới hạn 1–499 (thêm 1 bucket để bỏ bucket đang mở). Không suy ra large-trade ratio từ aggregate; trường này là unavailable.
- API: https://developers.binance.com/en/docs/derivatives/usds-margined-futures/market-data/rest-api/Taker-BuySell-Volume . Timestamp là đầu period. Bucket cuối được chấp nhận tối đa một period + 60 giây sau khi đóng; không có dữ liệu hợp lệ thì trả unavailable. Đây là context chậm, không phải tick-level scalping.
- Không sửa ngược các feature snapshot cũ: đầu vào prediction cũ không thể khôi phục chắc chắn. Trước khi huấn luyện/promotion tiếp, tách dataset theo mốc triển khai Alpha.25; kết quả cũ không được xem là bằng chứng hiệu quả của bản này.
- Các schema ML hiện có vẫn zero-fill feature thiếu khi materialize; chưa có missingness flags đầy đủ. Giữ shadow và đánh giá ngoài mẫu trước khi thay schema.
- Khi thiếu mark, equity còn là ước tính có cờ `missing_marks`/`equity_data_quality=degraded`. P1 không thay toàn bộ allocation/lifecycle thành fail-closed; việc chặn mọi entry khi mất quote và không cho exit dựa trên quote quá hạn thuộc P2.

## Kiểm chứng

`python -m pytest tests/ -q`

`node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js`

`tests/test_p1_correctness.py`: AI shadow/veto/timeout và bất biến giá, bucket thiếu/sai/future/stale, snapshot feature, partial PnL LONG/SHORT, equity/board nhất quán, live TTL, RSI, tách fold theo thời gian, train/load/backtest ensemble thật và bundle thiếu head.

Kiểm thử trước commit: 683 Python tests + 74 subtests và 11 JavaScript tests qua; bổ sung kiểm tra NaN/Inf ở portfolio context sau lượt tổng.

Môi trường Work có một lỗi baseline ở test subprocess SIGKILL (`/proc/<pid>/stat` không tồn tại); dùng CI Linux/Windows để xác nhận runtime trên host chuẩn. Không bỏ hoặc skip test này trong repo.

## Các mốc tiếp theo

| Mốc | Việc cần làm | Điều kiện nghiệm thu |
|---|---|---|
| P2: risk/execution | Chặn entry khi stale/missing quote; TTL cho exit, reset peak/replay, bảo vệ retention không xóa trade đang mở | Replay mất kết nối, duplicate/out-of-order, partial/gap; không thêm risk khi không định giá được |
| P3: tốc độ | Tách AI/train/SQLite nặng khỏi đường quote → quyết định; queue hữu hạn và backpressure | Báo p50/p95/p99 theo từng chặng, đo trên máy đích; không hứa delay cực thấp khi chưa đo |
| P4: dữ liệu | Missingness flags, feature schema version mới, PSI cho reference hằng, contract key theo symbol/exchange | Không lẫn coin/nguồn; drift giả lập được phát hiện; snapshot tái lập |
| P5: scalping | Nghiên cứu breakout-retest, liquidity sweep/reclaim, order-flow confirmation theo regime | So sánh baseline sau phí/spread/slippage, walk-forward và paper forward trên holdout khóa |
| P6: tự cải thiện | Candidate/champion, calibration theo regime, evidence gate và rollback | Không tự tăng risk theo confidence chưa calibration; chỉ promotion khi vượt gate đã định trước |
| P7: giao diện | Tối ưu dashboard/PWA trước; Windows/APK là client của backend | Backend ổn định, telemetry đủ, không nhân đôi engine trong mỗi ứng dụng |

Không có kiểm thử đơn vị nào chứng minh khả năng sinh lời. Hiệu quả chiến lược cần replay có chi phí và forward paper độc lập.

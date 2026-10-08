# Alpha.26 — P2: dữ liệu giá và an toàn thực thi paper

Nền: main `82f74d67a41328eab9190ff6c95d9b1a1a7527cf` (P1/PR #43 đã merge, CI thành công).

## Đã làm

| Hạng mục | Hành vi |
|---|---|
| Entry bid/ask | Thiếu/quá hạn giá của bất kỳ vị thế đang cấp vốn nào sẽ chặn entry mới; giữ setup để thử lại bằng quote mới. Báo `blocked_entries` và lý do. |
| Cấp vốn | Missing marks hoặc vị thế mất bản ghi tracker làm risk equity = 0 và chặn allocation, kể cả khi tắt circuit breaker tùy chọn. Cấp vốn cho fill live cùng transaction với lifecycle để lệnh sau nhìn thấy vốn đã cấp. |
| Exit | TTL riêng cho quote thoát; không dùng mark hay quote quá hạn làm giá khớp. Vị thế đã partial và đang DATA_REPAIR_PENDING vẫn xử lý stop bằng quote hợp lệ. |
| Thứ tự dữ liệu | Không cho quote thiếu sequence xóa cursor đã có; từ chối bool, timestamp/sequence phân số, NaN/Inf, duplicate và out-of-order. Không tự gắn thời gian hiện tại cho giá thiếu timestamp. |
| Peak equity | Bảng paper_equity_peaks lưu đỉnh kèm thời điểm quan sát. Sizing/replay chỉ đọc peak <= thời điểm đánh giá; kiểm tra lịch sử không ghi đè circuit breaker mới hơn. Dashboard dùng cùng peak. |
| Reset/replay | Đổi vốn chỉ với tài khoản pristine; đồng bộ peak/breaker khi đổi. Raw replay kiểm tra cả ledger, peak, số dư và breaker; dùng DB mới khi tạo thí nghiệm khác. |
| Tape | Định dạng execution-tape-v2 kiểm chứng cả lịch sử peak và số entry bị chặn; snapshot giữ TTL entry/exit để replay có cấu hình giống lúc ghi. |
| Retention | Sửa observed_at_ms; cleanup trong transaction. Giữ paper trades, signal snapshots, ledger/outcomes; pin toàn bộ raw history của contract active/repair và nhãn pending. Gặp orphan OPEN thì bỏ qua cleanup. |

## Cấu hình

```dotenv
EXECUTION_QUOTE_MAX_AGE_MS=2000
EXECUTION_EXIT_QUOTE_MAX_AGE_MS=2000
```

Cả hai TTL hợp lệ trong khoảng 100–15000 ms. Entry dùng giá ask cho LONG/bid cho SHORT; exit dùng phía ngược lại. Kiểm tra lại freshness tại lúc matching, vì quote có thể hết hạn trong queue. Không nhận được quote mới thì không có fill mới, kể cả khi giá cũ từng chạm SL/TP; lần quote hợp lệ tiếp theo có thể khớp xấu hơn do gap.

Gate portfolio live dùng timestamp thật đã lưu hoặc quote hợp lệ trong batch, không kéo dài tuổi quote theo thời gian nhận lại. Gate kiểm tra dữ liệu; các giới hạn spread, correlation, tổng risk, phí và sizing hiện có vẫn chạy. Nếu một setup bị từ chối cấp vốn vì giới hạn khác, tracker có thể tiếp tục quan sát virtual outcome; đó không phải vị thế đã cấp vốn.

Luồng OHLCV xác nhận nến vẫn là mô phỏng lịch sử causal: dùng nến đã đóng và equity point-in-time. Nó không được đổi thành thực thi tick live. Missing mark tại thời điểm allocation vẫn chặn cấp vốn. Không áp TTL 2 giây lên nến lịch sử để giả lập nó là bid/ask.

## Migration và vận hành

- Schema bổ sung tự khởi tạo. Giữ bản sao DB trước khi cập nhật một tiến trình đang chạy; không chạy hai phiên bản writer cùng DB.
- Peak scalar cũ không có lịch sử đầy đủ: seed tại updated_at_ms của account, không giả tạo peak tại các thời điểm sớm hơn. Peak lịch sử đã mất không thể tái dựng chính xác từ một số duy nhất.
- Tape v1 dùng lại checkout phiên bản đã ghi để kiểm chứng; Alpha.26 yêu cầu v2. File tape cũ không bị sửa/xóa.
- `vacuum_old_data(days_retention=30)` chỉ dọn raw bars/funding/liquidity cũ của contract không được pin. Không xóa signal/trade snapshots và không tuyên bố đã tổng hợp dữ liệu trước khi xóa.
- Chưa bật scheduler cleanup hay chạy VACUUM vật lý. Raw history ngoài cửa sổ retention có thể cần cho replay nghiên cứu cũ: lưu archive trước khi gọi cleanup nếu cần giữ khả năng tái lập lịch sử đó.
- Dữ liệu hợp lệ theo timestamp vẫn phụ thuộc timestamp nguồn đúng; kiểm chứng provenance/cache và schema missingness đầy đủ thuộc P4.

## Kiểm thử

`python -m pytest tests/ -q`

`node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js`

Regression mới: stale entry/exit, disconnect/recovery, missing sequence, partial trong data repair, cấp vốn khi thiếu mark, peak causal, không rewind breaker, reset pristine, replay nhiễm trạng thái, tape replay entry bị chặn, retention active/repair/pending labels, rollback khi cleanup lỗi và orphan position.

## Chưa làm — chờ quyết định phiên bản tiếp

| Mốc | Việc tiếp theo |
|---|---|
| P3 | Tách AI/train/DB nặng khỏi luồng quote; tối ưu queue/backpressure và đo p50/p95/p99 trên máy đích. |
| P4 | Feature missingness/schema version, provenance/cache, PSI dữ liệu hằng, dataset theo symbol/exchange và archive nghiên cứu. |
| P5 | Nghiên cứu chiến lược scalping theo regime, replay có chi phí và forward holdout. |
| P6 | Học thích nghi, candidate/champion, calibration và rollback có bằng chứng. |
| P7 | Dashboard/PWA rồi cân nhắc Windows/APK khi backend đủ ổn định. |

Phiên bản này vẫn paper, single-entry, không DCA. Chưa đo latency production hay chứng minh lợi nhuận. Hoàn thành P2 thì báo cáo đã làm/chưa làm và hỏi người dùng trước khi bắt đầu P3.

# Alpha.9 Architecture & Load Audit

## Kết luận ngắn

Nút thắt lớn nhất không nằm ở một indicator riêng lẻ mà ở việc workload live,
label resolution và research replay từng dùng chung một backlog. Alpha.9 tách
chúng theo provenance và batch budget, nên scanner có độ ưu tiên cao nhất.

## Điểm đã làm tốt

| Khu vực | Đánh giá |
|---|---|
| Point-in-time OHLCV | Chỉ dùng nến đóng, kiểm tra gap/alignment và giữ live/backtest cùng định nghĩa |
| Lifecycle | Entry confirmation, partial, breakeven, time-stop và TP/SL dùng chung simulator |
| Risk | Có 1%/lệnh, tổng risk, cùng hướng, correlation cluster và circuit breaker |
| Learning safety | Direction promotion có OOS gate; meta candidate-only; economic shadow-only |
| Quan sát | Paper board/dashboard tách setup chờ, fill đã xác nhận, PnL và event timeline |

## Điểm gây tải đã vá trong alpha.9

| Trước alpha.9 | Bản vá |
|---|---|
| `resolve_pending` mở nhiều connection/sample | Một connection/transaction cho một batch |
| Mọi pending sample chung một queue | Tách `live_scanner` và `historical_ohlcv_proxy` |
| Replay policy tải toàn bộ row + cached ID | SQL chỉ lấy cache-miss/DATA_GAP, có LIMIT |
| Bootstrap lịch sử không có cursor | Cursor bền theo factory/strategy/symbol/timeframe |
| Import offline kéo adapter mạng | Lazy import `DataCollector`/scorer/analyzer |
| Daily job khó thấy công việc khi model skip | Ledger ghi nhận factory work độc lập |
| Time budget trước đây không bao phủ hậu xử lý | Hết hạn thì resolver/replay được hoãn sang lượt kế tiếp |

## Khoảng trống còn lại và thứ tự ưu tiên

1. **Tách SQLite writer queue/process**: hiện scanner, dashboard và maintenance
   vẫn cùng một file WAL. Khi dữ liệu tăng lên hàng triệu row, nên có một
   writer thread duy nhất và read replica/snapshot cho dashboard.
2. **Incremental feature cache**: historical TA vẫn tính lại cửa sổ 250 nến ở
   mỗi event. Nên cache indicator state theo symbol/timeframe để giảm CPU.
3. **Partition/retention cho bars**: SQLite vẫn phù hợp giai đoạn paper, nhưng
   cần retention/Parquet archive hoặc DuckDB cho research dài hạn.
4. **Đo latency và queue depth**: thêm histogram thời gian collect/TA/DB,
   resolver backlog theo source và cảnh báo khi scan vượt chu kỳ.
5. **Historical context chất lượng cao**: order book/taker/derivatives
   point-in-time còn thiếu; không được nâng proxy thành bằng chứng live trước
   khi có nguồn dữ liệu đáng tin.
6. **Paper-only promotion protocol**: khi candidate đủ OOS, chạy champion vs
   challenger forward theo thời gian trước khi cân nhắc thay policy active.

## Cách chỉnh tải an toàn

- Máy yếu: giảm `OUTCOME_FACTORY_MAX_SYMBOLS_PER_RUN` xuống 1 và
  `OUTCOME_FACTORY_SAMPLES_PER_SYMBOL` xuống 32.
- Scanner bị trễ vì DB lớn: giảm `LEARNING_LIVE_RESOLVE_BATCH_SIZE` từ 250
  xuống 100; không giảm `SCAN_INTERVAL_SECONDS` để bù.
- Muốn research nhanh khi scanner nghỉ: chạy thủ công factory với
  `--max-symbols`, `--samples-per-symbol`, `--max-runtime-seconds` cao hơn rồi
  kiểm tra CPU/RAM/scan latency.

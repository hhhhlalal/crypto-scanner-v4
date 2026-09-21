# Changelog v4.0.0-alpha.3 — Portfolio Guard + Intrabar Early Warning

## Kết quả chính

- Gom LONG/SHORT đã khớp vào một bảng duy nhất; mỗi dòng tách rõ:
  `PAPER ĐÃ KHỚP`, hướng vị thế, `ĐÃ CẤP VỐN` hoặc `CHỈ THEO DÕI`.
- Thêm correlation exposure gate cho tài khoản giả định. Mặc định tối đa ba
  vị thế trong một cụm PnL correlation từ 0.75 trở lên.
- Gate dùng close 1h đã đóng tại đúng thời điểm fill, 72 nến lookback và tối
  thiểu 24 return đồng bộ. Chuỗi thiếu nến được ghép theo timestamp, không cắt
  hai mảng theo vị trí.
- Hướng LONG/SHORT được đưa vào correlation exposure để không đếm hedge như
  rủi ro cùng chiều.
- Trade bị chặn vốn vẫn tiếp tục được Paper Tracker đánh giá TP/SL nhằm giữ
  dataset outcome đầy đủ; chỉ account equity/margin không nhận trade đó.

## Cảnh báo TP/SL sớm

- `main.py` có vòng REST nhẹ mặc định 45 giây, chỉ hỏi current kline của các
  trade `OPEN/PARTIAL_OPEN`.
- Chỉ so high/low intrabar với TP1 và active stop đã chốt sẵn.
- Mỗi cảnh báo được lưu idempotent theo trade, loại touch và candle open time.
- Trạng thái ban đầu luôn là `PROVISIONAL`; replay nến đóng mới có quyền đổi
  thành `CONFIRMED` hoặc `INVALIDATED`.
- Luồng intrabar không thể xác nhận entry, không đổi paper-trade status và
  không được dùng làm nhãn huấn luyện.

## Tự học

Daily learning job từ alpha.2 được giữ nguyên: `main.py` claim tối đa một slot
mỗi ngày qua khóa SQLite, chạy candidate train, promotion gate, active-model
backtest, retest-plan backtest và outcome report ở nền.

## Cấu hình mới

```dotenv
PAPER_INTRABAR_ALERT_ENABLED=true
PAPER_INTRABAR_ALERT_INTERVAL_SECONDS=45
PAPER_INTRABAR_ALERT_MAX_SYMBOLS=100

PAPER_ACCOUNT_CORRELATION_LIMIT_ENABLED=true
PAPER_ACCOUNT_MAX_CORRELATED_POSITIONS=3
PAPER_ACCOUNT_CORRELATION_THRESHOLD=0.75
PAPER_ACCOUNT_CORRELATION_TIMEFRAME=1h
PAPER_ACCOUNT_CORRELATION_LOOKBACK_BARS=72
PAPER_ACCOUNT_CORRELATION_MIN_OBSERVATIONS=24
PAPER_ACCOUNT_CORRELATION_FAIL_CLOSED=true
```

Đây vẫn là hệ thống paper/read-only. Không có endpoint hoặc code path đặt
lệnh thật.

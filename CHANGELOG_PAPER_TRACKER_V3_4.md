# Changelog v3.4 — Persistent Paper Trade Tracker

## Đã bổ sung

- `learning/paper_trade_tracker.py`: đăng ký mọi setup LONG/SHORT đã qua gate
  và theo dõi tự động bằng nến đã đóng; không gọi API đặt lệnh.
- Hai bảng SQLite mới:
  - `paper_trades`: snapshot signal, plan, feature, funding, policy và outcome;
  - `paper_trade_events`: timeline bất biến `SIGNAL_CREATED`, `ENTRY_TOUCHED`,
    `ENTRY_FILLED`, `PARTIAL_TP`, `TP1`, `SL`, hết hạn...
- Lifecycle incremental không kết luận no-fill/open-expired khi chưa đủ nến.
- Policy quản lý lệnh được snapshot trên từng setup; thay `.env` sau này không
  viết lại kết quả của thí nghiệm đang chạy.
- Dedupe qua ID xác định và giới hạn số setup active mỗi coin để scan lặp mỗi
  phút không tạo hàng loạt lệnh giả.
- PnL theo R đã trừ fee, slippage và funding có dấu; ưu tiên settlement thật,
  fallback về funding snapshot point-in-time khi lịch sử chưa phủ đủ.
- Paper outcome được gộp, chống trùng và ưu tiên trong dataset meta-label.
  Meta model vẫn candidate-only, không tự can thiệp giao dịch.

## CLI mới

```powershell
python learning_cli.py paper-status
python learning_cli.py paper-trades --limit 20
python learning_cli.py paper-events <paper_trade_id>
python learning_cli.py paper-update
```

## Cấu hình mới

```dotenv
PAPER_TRACKER_ENABLED=true
PAPER_TRACKER_TIMEFRAME=15m
PAPER_TRACKER_HORIZON_BARS=48
PAPER_TRACKER_MAX_ACTIVE_PER_SYMBOL=1
```

`PAPER_TRACKER_HORIZON_BARS` phải không nhỏ hơn
`PLAN_ENTRY_EXPIRY_BARS`. Với mặc định 15m/48 nến, mỗi setup được quan sát tối
đa 12 giờ; time-stop hiện tại thường đóng sớm hơn nếu lệnh không tạo MFE đủ.

## Ý nghĩa thống kê

- `plans_total`: số setup duy nhất đã đăng ký;
- `no_fill_total`: entry không chạm hoặc chạm nhưng không có confirmation;
- `fill_rate_pct`: fill / (fill + no-fill), không tính setup vẫn đang chờ;
- `tp_rate_after_fill_pct`, `sl_rate_after_fill_pct`: mẫu số chỉ gồm lệnh đã
  fill và đã có outcome hợp lệ;
- `average_net_r_closed`, `profit_factor_net_r`: đã trừ chi phí/funding.

TP của lifecycle v3.4 là TP1. TP2 vẫn được snapshot để thiết kế và kiểm định
runner policy trong một phiên bản riêng, không đổi định nghĩa outcome giữa
chừng.


# Changelog v3.5 — Paper Position Board

## Kết quả

- Khi `main.py` vừa khởi động, trạng thái paper đã lưu được in ngay trước lúc
  quét; không phải đợi quét xong toàn bộ universe mới biết lệnh nào đang sống.
- Cuối mỗi chu kỳ có bảng riêng, luôn nằm gần con trỏ terminal:
  - setup `WAIT_ENTRY` / `WAIT_CONFIRMATION`;
  - vị thế `OPEN` / `PARTIAL_OPEN` tách riêng LONG và SHORT;
  - entry, mark, PnL giá %, gross-R, net-R ước tính, TP1/SL, funding và tuổi lệnh.
- Vị thế gần SL nhất được đưa lên đầu; setup đang nằm trong vùng entry được đưa
  lên đầu danh sách chờ.
- Có lệnh `python learning_cli.py paper-board --watch` để mở bảng riêng ở
  terminal thứ hai và tự refresh mà không gọi thêm API sàn.

## Tách dữ liệu live khỏi backtest

Ba cột `live_mark_price`, `live_mark_time_ms`, `live_mark_source` được migrate
idempotent vào `paper_trades`. Đây chỉ là snapshot hiển thị. Cột
`last_mark_price` từ nến đóng và lifecycle causal không thay đổi; giá intrabar
không được phép kích hoạt TP/SL hoặc đi vào dataset huấn luyện.

## Cấu hình

```dotenv
PAPER_BOARD_WAITING_LIMIT=15
PAPER_BOARD_POSITION_LIMIT=20
PAPER_BOARD_MARK_STALE_SECONDS=900
```

`PAPER_BOARD_POSITION_LIMIT` áp dụng riêng cho mỗi nhóm LONG và SHORT. Khi còn
nhiều bản ghi hơn giới hạn, bảng hiển thị số lượng bị ẩn thay vì âm thầm bỏ qua.

## Cách dùng khuyên nghị

Terminal 1:

```powershell
python main.py
```

Terminal 2:

```powershell
python learning_cli.py paper-board --watch --interval-seconds 5
```

PnL trên board là biến động giá theo hướng vị thế, chưa nhân đòn bẩy. Vì chưa
có giả định position sizing, board không bịa PnL theo USDT hay ROI tài khoản.

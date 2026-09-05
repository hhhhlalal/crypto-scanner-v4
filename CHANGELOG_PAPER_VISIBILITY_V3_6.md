# Changelog v3.6 — Paper Visibility

## Hiển thị và nhận diện phiên bản

- Thêm dấu phiên bản `3.6.0-paper-board` cho `main.py`, `learning_cli.py` và
  `paper_board.py`; `main.py` in banner lớn ngay khi khởi động.
- Thêm `paper_board.py` để không phụ thuộc subcommand khó nhớ và
  `start_paper_board.bat` để mở dashboard trực tiếp trên Windows.
- Board luôn có lịch sử event gần nhất, ngay cả khi không còn setup/vị thế mở.

## Trạng thái lifecycle rõ ràng

- Setup mới: `SETUP ĐÃ GHI NHẬN → CHỜ ENTRY`.
- Chạm vùng: `ĐÃ CHẠM ENTRY → CHỜ NẾN XÁC NHẬN`.
- Fill: `ENTRY ĐÃ KHỚP`.
- Sau fill: partial TP, TP1, SL, hòa vốn, time-stop hoặc data gap.
- Không fill: báo rõ setup hết hạn không khớp/không xác nhận.

Các transition mới được in thành một khối `!!!!` ở terminal và push ntfy một
lần. Setup notification đã mang trạng thái chờ entry nên event
`SIGNAL_CREATED` không bị gửi thành thông báo trùng thứ hai.

## Dữ liệu và an toàn

- `paper_trade_events` vẫn là nguồn audit chính; board đọc 10 event mới nhất
  theo mặc định, chỉnh bằng `PAPER_BOARD_RECENT_EVENTS_LIMIT`.
- Mark live chỉ để hiển thị PnL. TP/SL vẫn phải được kết luận bằng nến đóng.
- Không thêm code đặt lệnh thật, không xóa database và không đổi dữ liệu model.

# Realtime setup v3

## Bản vá v3.2 — funding-aware

- Lấy rate live, countdown, chu kỳ 1h/4h/8h, cap/floor, lịch sử gần,
  mark/index basis bằng API public Binance; rate live dùng một bulk request.
- Phân biệt đúng `LONG trả SHORT` khi rate dương và `SHORT trả LONG` khi âm.
- Entry bên trả phí được dịch về mép có lợi nhưng không ra khỏi vùng retest;
  bên nhận funding không được đuổi giá.
- Gate setup dùng R:R sau funding; funding cực đoan chỉ xác nhận squeeze khi
  volume cùng hướng, không tự tạo lệnh đảo chiều.
- SQLite lưu snapshot và lịch sử settlement; backtest cộng/trừ đúng dấu và
  chỉ tính các kỳ thật sự nằm trong khoảng giữ lệnh.
- Thêm `learning_cli.py collect-funding` cho database OHLCV đã có sẵn.

## Bản vá v3.1 — cân bằng LONG/SHORT

- Xác nhận bằng unit test rằng cả nhánh QUALIFIED LONG và QUALIFIED SHORT
  đều dựng được Entry/SL/TP và setup hạng B.
- Shortlist derivatives, order book và danh sách output giữ 35% slot cho mỗi
  phía khi cả LONG và SHORT đều có ứng viên đạt gate.
- Không ép hai chiều: nếu chỉ một phía đủ volume/trend/thanh khoản/R:R, bot
  chỉ gửi phía đó.

## Thông báo không lặp

- Vòng đầu giữ đúng thứ tự: tin thị trường → movers → từng setup.
- Từ vòng thứ hai chỉ gửi setup mới hoặc thay đổi đáng kể.
- Không còn gửi lại news/movers/`CHỜ SETUP` ở mỗi vòng.
- Setup đang còn hiệu lực nhưng không đổi sẽ không bị spam lại.
- Setup mất điều kiện rồi đủ chuẩn trở lại được coi là cơ hội mới.

## Quét nhanh hơn

- Nhịp mặc định 60 giây, tính từ lúc bắt đầu vòng trước.
- Cache OHLCV theo thời điểm đóng nến và cache kết quả TA theo signature.
- Một bulk ticker thay cho một ticker request trên mỗi coin.
- Chỉ fetch funding/OI/long-short cho tối đa 50 coin gần gate; cache 5 phút.
- Training LightGBM chạy nền, không chặn chu kỳ tín hiệu kế tiếp.

## Nhiều cơ hội hợp lệ hơn

- Hạng A giữ gate mạnh cũ.
- Hạng B nhận diện pha sớm hơn nhưng vẫn bắt buộc volume cùng phe, đa khung,
  retest, taker flow không đối nghịch và R:R tối thiểu 1.2.
- Shortlist liquidity tăng 14 → 24; output tối đa tăng 5 → 10.
- Không đặt quota tối thiểu: thị trường xấu vẫn có thể không phát lệnh.

## Nâng cấp `.env` cũ

Chạy trong PowerShell:

```powershell
.\upgrade_realtime_v3.ps1
```

Script chỉ cập nhật khóa hiệu năng/setup; giữ nguyên API key, secret và
`NTFY_TOPIC` hiện có.

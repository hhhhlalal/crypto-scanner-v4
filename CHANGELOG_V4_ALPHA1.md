# Changelog v4.0.0-alpha.1 — Training Dashboard

## Mục tiêu

Biến các màn hình paper rời rạc trong terminal thành một bảng điều khiển local
dễ quan sát mỗi ngày, nhưng chưa trao cho giao diện quyền điều khiển scanner,
training hoặc gửi lệnh ra sàn.

## Thành phần mới

- `training_app.py`: launcher Windows/Linux, mặc định bind `127.0.0.1:8765`.
- `app_dashboard/service.py`: hợp đồng JSON ổn định, gom Paper Position Board,
  tài khoản 100 USDT, lịch sử đóng lệnh và trạng thái learning.
- `app_dashboard/web.py`: API aiohttp local, cache ngắn, chạy truy vấn SQLite ở
  worker thread và đặt security headers.
- `app_dashboard/static/`: giao diện responsive tự refresh; tách setup chờ,
  Long, Short, PnL, lịch sử, lifecycle và model health.
- `start_training_app.bat`: mở app bằng double-click trên Windows.

## API alpha

- `GET /api/v1/health`
- `GET /api/v1/dashboard`
- `GET /api/v1/account/history`
- `GET /api/v1/trades/{paper_trade_id}/events`

Tất cả endpoint đều read-only. Không có endpoint đặt lệnh, update lifecycle,
train hoặc promote model.

## Hiệu năng SQLite

- Thêm index theo truy vấn lịch sử account `(account_id, allocation_status,
  closed_at_ms DESC)`.
- Thêm index event toàn cục `(event_time_ms DESC, event_id DESC)` cho lifecycle
  feed.
- Chạy `PRAGMA optimize` sau migration idempotent.
- Learning summary cache 60 giây; tracker summary/history cache 10 giây; phần
  vị thế live dùng cache ngắn cấu hình được.

## Chạy

```powershell
pip install -r requirements.txt
python main.py
# terminal thứ hai
python training_app.py
```

Mở `http://127.0.0.1:8765` nếu trình duyệt không tự bật.


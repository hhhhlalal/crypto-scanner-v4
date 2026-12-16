# Cài đặt, chạy scanner và cấu hình thông báo

[Mục lục](../README.md) · [Cài đặt](START.md) · [Tín hiệu](SIGNALS.md) · [Học và kiểm định](LEARNING.md)

Hệ thống Python bất đồng bộ quét động các cặp USDT Futures đủ thanh khoản,
ưu tiên **volume có hướng**, tìm **vùng hồi/retest** thay vì đuổi giá, đọc
**order book live** và có thể gửi chuỗi thông báo có thứ tự bằng **ntfy**.
Push điện thoại mặc định tắt; Telegram đã được loại bỏ khỏi luồng chính.

> ⚠️ Đây là công cụ hỗ trợ phân tích định lượng, không phải lời khuyên đầu tư.

## 1. Có cần server public không?

**Không.** Nếu bạn bật thông báo, scanner chỉ POST qua `ntfy.sh`
nội dung vào `https://ntfy.sh/<topic>`, còn bạn nhận push trên điện thoại bằng
app ntfy hoặc xem trực tiếp trên web app.

Dashboard v4 chạy **local** tại `http://127.0.0.1:8766/ml`, đọc cùng SQLite với
scanner và không cần port-forward, domain hay VPS. Mặc định máy khác trong
mạng cũng không truy cập được dashboard này.

Nếu muốn dùng push điện thoại, bạn chỉ cần:

1. Cài app ntfy trên điện thoại.
2. Subscribe vào đúng `NTFY_TOPIC`.
3. Scanner POST tín hiệu tới topic đó.

Không cần mở port, port-forward, domain, VPS hay Cloudflare Tunnel.

## 2. Cấu trúc mã nguồn

Xem [bản đồ mã nguồn](../ARCHITECTURE.md) để chọn thư mục cần sửa và
[bảng đổi đường dẫn](../IMPORTS.md) để cập nhật script riêng.

## 3. Cài đặt

**Python khuyến nghị: 3.10 trở lên.** Bản này dùng `pandas-ta-classic`, nên không bị lỗi khi bạn đang dùng Python 3.10.

### Windows PowerShell

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

### Linux/macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
test -f .env || cp .env.example .env
```

Mặc định hệ thống không gửi ra app:

```env
NTFY_ENABLED=false
NTFY_TOPIC=
```

Scanner, paper tracker, tài khoản giả định và Training App vẫn hoạt động đầy
đủ ở chế độ này. Nếu muốn bật lại push ntfy, đổi:

```env
NTFY_ENABLED=true
NTFY_TOPIC=replace-with-your-private-random-topic
```

Nên dùng topic dài và khó đoán. Topic public có thể bị người khác biết nếu bạn
chia sẻ nó; vì vậy không dùng tên quá dễ đoán như `crypto`, `signal` hoặc
`scanner`.

## 4. Nhận tín hiệu trên điện thoại

Trong app ntfy, subscribe vào:

```text
replace-with-your-private-random-topic
```

Hoặc mở:

```text
https://ntfy.sh/app
```

và subscribe cùng topic.

## 5. Chạy scanner

```bash
python main.py --version
python main.py
```

Bản hiện tại phải in đúng:

```text
Crypto Scanner 4.0.0-alpha.10-regime-aware-evaluation
```

Nếu không thấy chuỗi trên, thư mục đang chạy chưa được cập nhật lên v4 alpha.

Chạy một vòng để test:

```bash
python main.py --once
```

### 5.1. Mở Training App v4

Giữ `python main.py` chạy ở terminal thứ nhất. Ở terminal thứ hai:

```powershell
python training_app.py
# hoặc chạy qua cross-platform service manager:
python -m ops.service web
```

Trình duyệt sẽ tự mở `http://127.0.0.1:8766/ml`. Bảng giá/PnL cập nhật mỗi 1
giây sau phản hồi; các báo cáo còn lại mỗi 5 giây. Dashboard hiển thị:

- equity, balance, PnL đã chốt/chưa chốt và drawdown;
- setup đang chờ entry, live vừa chạm vùng, chờ nến đóng/xác nhận và số nến còn lại;
- một bảng vị thế đã khớp thống nhất, ghi rõ LONG/SHORT, PnL giá, PnL tài
  khoản, trạng thái cấp vốn, TP/SL, funding và cảnh báo intrabar;
- lịch sử lệnh đóng, fill rate, TP/SL rate và profit factor;
- số nến/sample/nhãn, độ phủ funding, model candidate và nhật ký daily job.

Nhấp vào một setup hoặc lệnh để mở toàn bộ timeline lifecycle. App này chỉ
đọc snapshot: không đặt lệnh, không tự đóng lệnh, không train và không gọi API
sàn. `main.py` vẫn là tiến trình cập nhật dữ liệu và nhận daily learning job.

Badge trong Entry Queue có nghĩa chính xác:

- `CHỜ ENTRY`: giá chưa chạm vùng;
- `LIVE CHẠM · CHỜ NẾN ĐÓNG`: giá intrabar đang trong vùng nhưng **chưa khớp**;
- `ĐÃ CHẠM · CHỜ XÁC NHẬN`: một nến đóng đã chạm vùng nhưng chưa có nến xác nhận;
- chỉ `OPEN/PARTIAL_OPEN` mới xuất hiện trong **Vị thế paper đã xác nhận
  khớp** và có PnL giá;
- `ĐÃ CẤP VỐN` nghĩa là lệnh tác động equity tài khoản 100 USDT;
- `CHỈ THEO DÕI` nghĩa là tracker vẫn đo outcome để học nhưng tài khoản không
  cấp vốn (ví dụ cụm tương quan đã đủ ba vị thế).

Nếu mark quá cũ, app ghi `GIÁ CŨ TRONG VÙNG`; trạng thái này tuyệt đối không
được coi là fill. Cách tách này giữ backtest causal và tránh biến một lần giá
intrabar lướt qua vùng thành lệnh paper giả.

Chu kỳ đầu tiên sau khi khởi động gửi theo đúng thứ tự:

```text
1. Tin tức thị trường nổi bật + Fear & Greed
2. Danh sách coin đang được đẩy / sập mạnh (giá phải đi cùng volume)
3+. Mỗi setup hợp lệ là một thông báo riêng
```

Từ chu kỳ thứ hai, bot **không gửi lại news, movers hoặc setup cũ**. Nó chỉ
gửi setup mới hoặc setup thay đổi đáng kể: đổi hướng/hạng, chuyển trạng thái
entry, score lệch ít nhất 5 điểm, vùng Entry/SL/TP dịch ít nhất 0.25 ATR,
funding đổi tối thiểu 5 bps/đổi dấu hoặc vừa qua một kỳ settlement.
Không có cơ hội mới thì bot im lặng; breaking news thực sự mới vẫn chạy qua
monitor độc lập.

Nếu đang nâng cấp từ bản trước và muốn giữ nguyên API key/topic trong `.env`,
chạy một lần:

```powershell
.\scripts\upgrade_realtime_v3.ps1
```

Sau đó migration SQLite chạy tự động. Để chấm lại những TradePlan lịch sử
đã được snapshot bằng lifecycle mới mà không ghi đè kết quả cũ:

```powershell
Copy-Item .\data\learning.db .\data\learning.backup.db
python learning_cli.py status
python learning_cli.py replay-plans
python learning_cli.py analyze-outcomes
python learning_cli.py meta-status
python learning_cli.py train-meta
```

`train-meta` luôn tạo **candidate-only**; scanner không tự nạp model này.
Chi tiết từng lỗi, file được vá và dữ liệu còn thiếu nằm trong
`PATCH_MAP_V3_3.md`.

Log `LEARNING.data_quality` cho biết số frame bị loại và 5 nguyên nhân phổ
biến nhất. Nếu số setup giảm, kiểm tra mục này trước khi nới score/R:R; dữ
liệu gap hoặc stale không nên được biến thành tín hiệu chỉ để tăng số lệnh.

## 7. Retry và chống mất tín hiệu

Khi `NTFY_ENABLED=true`, `NtfyNotifier` có:

- timeout mặc định 10 giây;
- tối đa 3 lần retry sau lần gửi đầu;
- backoff 1s → 2s → 4s → tối đa 8s;
- retry các lỗi tạm thời như 408/425/429/5xx;
- không retry lỗi cấu hình/auth 4xx không phù hợp;
- tự chia message nếu vượt giới hạn kích thước;
- khóa chuỗi gửi để breaking news không chen giữa thông báo 1 → 2 → 3+;
- nếu một bước gửi thất bại thì dừng chuỗi, tránh xuất hiện thông báo số 2
  mà thiếu thông báo số 1.

## 8. Free tier và giới hạn

ntfy.sh hiện cho phép sử dụng miễn phí không cần tạo tài khoản. Dịch vụ có
rate limit; vì scanner chỉ gửi một báo cáo mỗi chu kỳ nên mức sử dụng thông
thường thấp hơn rất nhiều so với giới hạn này.

Nếu gặp HTTP 429 hoặc không muốn gửi ra app, đặt `NTFY_ENABLED=false` rồi
khởi động lại `main.py`. Bot sẽ không tạo request ntfy và cũng không chạy vòng
retry; việc thu thập dữ liệu, paper lifecycle và học máy không bị ảnh hưởng.

## 9. Giữ webhook JSON

Nếu sau này bạn muốn đẩy dữ liệu đồng thời sang một hệ thống khác, lớp
`WebhookNotifier` vẫn còn trong `notifier/__init__.py`. Luồng mặc định hiện tại chỉ dùng
ntfy để bỏ hẳn Telegram.

## 10. Bảo mật

Không commit `.env` thật lên git. Không đăng `NTFY_TOPIC` lên nơi công khai.
Nếu cần kiểm soát truy cập mạnh hơn, có thể dùng tài khoản/token của ntfy hoặc
self-host một ntfy server riêng.

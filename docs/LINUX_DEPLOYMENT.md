# Alpha.22.1 — chạy scanner như dịch vụ Linux

Mục tiêu: đóng SSH/laptop vẫn chạy, tự chạy sau reboot, phục hồi khi tiến trình
thoát lỗi, và kiểm tra lần quét thành công. Hỗ trợ triển khai Ubuntu 24.04 LTS
trên x86_64 (AMD/Intel) và aarch64 (Ampere A1). Không cần domain hay public
dashboard. Bộ cài không tạo tài nguyên cloud hoặc thay đổi billing.

## 1. Điều kiện và giới hạn

- VPS đã Running; SSH vào được bằng user `ubuntu` và private key giữ trên máy bạn.
- Python 3.12 mặc định Ubuntu 24.04; service chấp nhận 3.10–3.13.
- Chỉ một máy chạy scanner chính. Khóa dịch vụ chỉ bảo vệ các runner dùng cùng
  `--runtime-dir` trên một host; không chống bản `python main.py` trực tiếp hoặc
  scanner trên laptop khác. Dừng bản cũ trước khi chuyển vận hành.
- AMD E2.1.Micro RAM 1 GB chưa được chứng minh đủ chạy workload hiện tại.
  CI ARM64/x64 không thay thế đo tải trên VPS. Không tự giảm coin, đổi nhịp quét,
  tắt learning, hoặc nới gate để làm cho cấu hình nhỏ có vẻ chạy được.
- Health ở bản này là tiến trình + tiến độ quét (`symbols_scanned > 0` và chu kỳ
  kết thúc không lỗi). Không chứng minh mọi giá đều mới, ntfy gửi thành công,
  model tốt, DB hoàn toàn đúng nghiệp vụ, hay mọi background task khỏe.
- Chưa có external heartbeat, tự restart khi treo, backup tự động, updater hoặc
  rollback DB. Đây là các phần Alpha.22 tiếp theo. Không restart vô hạn khi sàn lỗi.

## 2. Cài lần đầu trên VPS

Chạy các lệnh này **trong SSH trên Ubuntu**, không chạy trong PowerShell Windows:

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip libgomp1 ca-certificates
git clone https://github.com/hhhhlalal/crypto-scanner-v4.git
cd crypto-scanner-v4
git switch main
git pull --ff-only origin main
git rev-parse HEAD
sudo bash deploy/linux/install.sh "$PWD"
```

Chỉ chạy sau khi PR Alpha.22.1 đã merge. Có thể checkout một commit đã review
thay `main`. Installer lấy **commit HEAD**, không lấy file chưa commit, `.env`
untracked hay dữ liệu vận hành từ working tree. Không chứa token trong URL clone.

Bộ cài tạo user `crypto-scanner` không đăng nhập, cài dependencies dưới user đó,
lưu `requirements.resolved.txt`, rồi khóa thư mục code về root. Chỉ nhận wheel
để lỗi thiếu package ARM xuất hiện rõ, không tự build nặng trên VPS nhỏ.
Một số dependencies dùng range nên đây chưa phải lockfile tái lập tuyệt đối.

| Đường dẫn | Mục đích |
|---|---|
| `/opt/crypto-scanner/releases/<commit>` | Code và virtualenv cho đúng commit |
| `/opt/crypto-scanner/current` | Liên kết tới bản cài |
| `/etc/crypto-scanner/scanner.env` | Cấu hình/secrets, root ghi, service đọc |
| `/var/lib/crypto-scanner/data` | SQLite và dữ liệu vận hành |
| `/var/lib/crypto-scanner/models` | Model, metadata, registry và artifacts |
| `/run/crypto-scanner` | Khóa và status JSON tạm, mất sau reboot |

**Installer không start/enable dịch vụ, không ghi DB và không ghi đè bản cài cũ.**
Nếu cài lỗi giữa chừng, giữ output lỗi và kiểm tra các đường dẫn trên trước khi
thử lại. Installer từ chối user/thư mục cũ để không vô tình xóa dữ liệu; không dùng
`rm -rf` để xử lý một máy đã có dữ liệu. Cập nhật bản cài chưa được tự động hóa.

## 3. Cấu hình và chuyển dữ liệu trước lần start đầu

```bash
sudoedit /etc/crypto-scanner/scanner.env
```

Chuyển các giá trị strategy, exchange, notification và learning từ `.env` đang
dùng vào file này. Giữ các đường dẫn data/models/log trong persistent state-dir;
đường dẫn tương đối được tính từ `/var/lib/crypto-scanner`. Các giá trị dotenv là
literal, không chạy shell, không mở rộng `${VAR}`. Không dán secrets vào PR/log.
File cấu hình tường minh này được ưu tiên; service không tự tìm `.env` khác.

Để tiếp tục lịch sử hiện tại: dừng scanner, dashboard và các CLI ghi DB trên máy
cũ; chuyển bản sao nhất quán của **cả data và models** vào các thư mục tương ứng.
Không copy riêng `.db` đang ghi WAL; dùng SQLite Backup API hoặc bản sao offline
đã đóng mọi kết nối. Giữ bản gốc để phục hồi. Registry/model bundles có thể chứa
đường dẫn tuyệt đối từ máy cũ: phải kiểm tra và xử lý migration trước khi start;
không sửa mù đường dẫn trong DB. Bản này chưa cung cấp công cụ chuyển registry.

Sau khi chuyển xong, cấp ownership cho đúng hai thư mục dữ liệu của dịch vụ:

```bash
sudo chown -R crypto-scanner:crypto-scanner /var/lib/crypto-scanner/data /var/lib/crypto-scanner/models
sudo -u crypto-scanner /opt/crypto-scanner/current/.venv/bin/python /opt/crypto-scanner/current/ops/service.py preflight
```

Preflight kiểm tra import thư viện (kể cả LightGBM), config, quyền ghi, đường dẫn
và SQLite `quick_check` nếu DB tồn tại. Không gọi API sàn, không tạo DB mới,
không tự xác minh khả năng nạp model cũ hay mọi artifact registry.
`database: new` nghĩa là chưa có DB: nếu muốn giữ lịch sử cũ, hoàn tất migration
trước khi start. Nếu báo lỗi, kiểm tra `error_type`, packages và quyền/config;
không đưa toàn bộ file env lên chat để debug.

## 4. Bật và quản lý

Sau khi đã review config, xác minh dữ liệu/model và dừng scanner trên máy cũ:

```bash
sudo systemctl enable --now crypto-scanner
sudo systemctl status crypto-scanner --no-pager
sudo journalctl --namespace=crypto-scanner -u crypto-scanner -n 100 --no-pager
```

Lệnh sau chỉ đọc status, không cần file secrets hoặc đọc DB:

```bash
sudo -u crypto-scanner /opt/crypto-scanner/current/.venv/bin/python /opt/crypto-scanner/current/ops/service.py status --sample-seconds 5
```

| Exit code | Ý nghĩa |
|---|---|
| 0 | Tiến trình đúng identity, chu kỳ gần nhất thành công và chưa quá cũ |
| 1 | Đang khởi động, chưa có chu kỳ hoàn tất, trong startup grace |
| 2 | Không xác minh được, tiến trình chết/dừng, chu kỳ lỗi hoặc quá cũ |

Mặc định startup grace và stale threshold là 900 giây; có thể đặt
`--startup-seconds` và `--stale-seconds` theo thời gian quét đo được. Status dùng
boot ID và process start ticks để không nhầm PID tái sử dụng thành bot còn sống.
`cpu_percent_one_core` lấy mẫu ngắn, 100% tương đương một core; `rss_bytes` là RAM
resident của tiến trình, không phải toàn máy hoặc mọi subprocess. So sánh thêm:

```bash
free -h
df -h /var/lib/crypto-scanner
sudo systemctl show crypto-scanner -p MainPID -p NRestarts -p MemoryCurrent -p CPUUsageNSec
```

Dừng/start thủ công:

```bash
sudo systemctl stop crypto-scanner
sudo systemctl start crypto-scanner
```

Service gửi SIGTERM, cho tối đa 120s để dừng sạch rồi systemd buộc dừng cả group.
Crash được restart sau 15s, tối đa 5 lần start trong 10 phút. Dừng bằng `stop`
không tự restart. Nếu chạm giới hạn, sửa nguyên nhân rồi `reset-failed` và start.
Không xóa `scanner.lock` để né khóa. Code 73 là đã có runner khác, không retry.

Service dùng journal namespace riêng: mục tiêu giới hạn 200 MB, file 20 MB và
retention 7 ngày; đây là chính sách xoay log, không phải quota cứng toàn ổ đĩa.
`journalctl --namespace=crypto-scanner` là lệnh đúng để xem log. File log loguru
bị tắt riêng trong template deployment; chạy cũ vẫn giữ mặc định file log 14 ngày.

## 5. Kiểm tra nghiệm thu trên VPS thật

1. Preflight đạt; nạp model hiện có và truy cập API sàn từ IP VPS thành công.
2. Scanner có ít nhất một chu kỳ thành công; kiểm tra ntfy riêng.
3. Đóng SSH, mở lại: PID/uptime tiếp tục tăng, dữ liệu tiếp tục cập nhật.
4. Reboot có kiểm soát: dịch vụ tự lên và status chuyển starting → healthy.
5. Theo dõi 72 giờ: scan latency, RAM/CPU, dung lượng DB và lỗi rate limit.
6. Chỉ thử SIGKILL/crash recovery trên bản thử với DB sao chép; không phá bản
   vận hành để chứng minh restart.

CI có hai job deployment Ubuntu 24.04 x64/ARM64: installer thật, preflight, unit
tests vận hành và systemd crash recovery dùng **worker giả không gọi mạng**.
Chưa có benchmark VPS 1 GB/6 GB, reboot test trên Oracle hay thử DB/model của bạn.
Dashboard service/truy cập riêng, backup và giám sát ngoài VPS ở bước tiếp theo.

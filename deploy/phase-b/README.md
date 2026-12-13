# Giai đoạn B · bộ lệnh chạy paper trên dữ liệu thị trường thực tế

Chỉ paper và dữ liệu công khai. Không cần khóa API, không gửi lệnh, không dùng cơ sở dữ liệu
vận hành. Không đổi tham số trong thời gian thử. Mọi thư mục dữ liệu là thư mục mới, không
commit lên GitHub (`data/` đã nằm trong `.gitignore`).

Máy chạy phải: truy cập được `https://fapi.binance.com` và `wss://fstream.binance.com` (không
bị HTTP 451 theo vị trí), luôn bật trong 72 giờ, có systemd (Linux) hoặc chạy được
`ops/windows.ps1` (Windows). Môi trường cloud của Claude không đạt hai điều kiện đầu, xem
`docs/reviews/phase-b/00-environment-check.md`.

## Bước 1 · kiểm tra môi trường

```bash
git fetch origin && git checkout --detach origin/main && git rev-parse HEAD
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=true
python deploy/phase-b/check_env.py --ws-seconds 10 --output env.json   # mã 0 mới đi tiếp
python -m tests.a2_a1_acceptance && python -m tests.a2_phase_a_audit && python -m tests.a2_money_audit
```

`check_env.py` báo phiên bản, CPU, RAM, ổ đĩa, DNS, HTTP tới `/fapi/v1/time` và lệch đồng hồ,
loại hợp đồng BTCUSDT và ETHUSDT (phải là `PERPETUAL`, ký quỹ USDT), số báo giá bookTicker qua
WebSocket và độ trễ nhận p50/p95/p99, sao lưu và khôi phục SQLite, tiến trình scanner đang chạy.

## Bước 2 · luồng dữ liệu

Lô thử 60 giây bằng công cụ có sẵn, rồi kiểm tra:

```bash
python -m portfolio_research capture --symbols BTC/USDT ETH/USDT --seconds 60 --output data/phase-b/preflight-001
python -m ops.capture_quality data/phase-b/preflight-001     # cần status replay_input_only, mã 0
```

Chỉ đi tiếp khi lô đạt. Sau đó thu 60 phút thành 6 lô 10 phút liên tiếp (mỗi lô dưới
`max_events` 50 000; nếu một lô báo `capture_event_budget_exhausted`, chạy lại với lô ngắn hơn
ở thư mục mới):

```bash
python deploy/phase-b/capture_hour.py --run data/phase-b/hour-001 --batches 6 --batch-seconds 600
```

`summary.json` ghi trạng thái, số báo giá và lý do chặn từng lô; `gaps.jsonl` ghi khoảng trống
giữa hai lô. Các lô không bị ghép. Mã thoát 1 khi có lô quarantine: tìm nguyên nhân trong
`batch-NNN.quality.json` trước khi sang bước 3.

## Bước 3 · paper 24 giờ

Hai đường chạy song song trên cùng một máy:

1. Dịch vụ paper chính thức (một tài khoản, mặc định 100 USDT, giữ nguyên cấu hình rủi ro).
   Linux theo `docs/LINUX_DEPLOYMENT.md`:

   ```bash
   sudo bash deploy/linux/install.sh "$PWD"
   sudoedit /etc/crypto-scanner/scanner.env        # không thêm khóa giao dịch
   sudo -u crypto-scanner /opt/crypto-scanner/current/.venv/bin/python /opt/crypto-scanner/current/ops/service.py preflight
   sudo systemctl enable --now crypto-scanner
   ```

   Windows theo `docs/WINDOWS_SETUP.md`: `powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Start -NoNotifications`.

2. So sánh bốn mức vốn 2, 10, 50, 100 USDT: thu các lô liên tiếp như bước 2 (một bộ thu duy nhất),
   rồi phát lại từng lô đạt cho bốn mức, mỗi mức một sổ SQLite riêng, chỉ khác số dư ban đầu:

   ```bash
   python deploy/phase-b/capital_levels.py --run data/phase-b/hour-001 --output data/phase-b/levels-001
   ```

   Lô quarantine không được phát lại và được ghi lý do trong `summary.json`.

Cho 24 giờ, chạy `capture_hour.py --batches 144 --batch-seconds 600` trong một service hoặc
tmux trên máy luôn bật.

## Kiểm tra trạng thái và dừng an toàn

```bash
sudo systemctl status crypto-scanner --no-pager
sudo -u crypto-scanner /opt/crypto-scanner/current/.venv/bin/python /opt/crypto-scanner/current/ops/service.py status --sample-seconds 5
sudo journalctl --namespace=crypto-scanner -u crypto-scanner -n 100 --no-pager
sudo systemctl stop crypto-scanner        # SIGTERM, chờ tối đa 120 giây
```

Windows: `.\ops\windows.ps1 -Action Status` và `.\ops\windows.ps1 -Action Stop`.

## Báo cáo

Kết quả thật ghi vào `docs/reviews/phase-b/` (00 đến 08) theo mốc 60 phút, 6 giờ, 24 giờ và
72 giờ. Chưa có dữ liệu thì không điền số.

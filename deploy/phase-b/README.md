# Giai đoạn B · bộ lệnh chạy paper trên dữ liệu thị trường thực tế

Chỉ paper và dữ liệu công khai. Không cần khóa API, không gửi lệnh, không dùng cơ sở dữ liệu
vận hành. Không đổi tham số trong thời gian thử. Mọi thư mục dữ liệu là thư mục mới, không
commit lên GitHub (`data/` đã nằm trong `.gitignore`).

Trên máy cá nhân, xem [cách kiểm tra riêng cho Windows và Linux](../../docs/reviews/phase-b/reproduce-on-host.md).
Máy cần nhận được cả HTTPS và WebSocket công khai của Binance USD-M và duy trì kết nối
trong suốt thời gian đo. Chỉ tắt màn hình nếu cần. Bước kiểm tra không bật dịch vụ.
Chưa chạy thử dài hạn khi chưa đạt [các điều kiện Alpha.33](../../docs/reviews/phase-b/alpha-33-plan.md).

## Bước 1 · kiểm tra môi trường

```bash
set -euo pipefail
git fetch origin && git checkout --detach origin/main && git rev-parse HEAD
python -m venv .venv && . .venv/bin/activate && python -m pip install -r requirements.txt pytest
python -m pip check
export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=true
export LEARNING_AUTO_TRAIN=false LEARNING_AUTO_PROMOTE=false META_LABEL_AUTO_TRAIN=false
export ECONOMIC_AUTO_TRAIN=false ECONOMIC_AUTO_PROMOTE_SHADOW=false ACTIVE_LEARNING_TRAINING_ENABLED=false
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

### Một phiên liên tục, nhiều tệp

Sau khi bước 1 và lô 60 giây đều đạt, dùng đường v2 dưới đây để kiểm tra tính liên tục.
Chạy từ một checkout Git riêng, cùng cấu hình và phiên bản mã cho cả lượt thu và phát lại.
Mỗi lệnh cần trả 0 trước khi chạy lệnh sau. Trên PowerShell, dùng Python trong môi trường ảo
và kiểm tra `$LASTEXITCODE` sau từng lệnh. Thử v2 trong 60 giây trước.

~~~bash
python -m ops.phase_b_session capture data/phase-b/short-001 --seconds 60 --part-events 1000
python -m ops.capture_quality data/phase-b/short-001
python -m ops.phase_b_session replay data/phase-b/short-001 --output data/phase-b/check-001
~~~

Khi đã xem kết quả ngắn đạt, thử tối đa một giờ ở thư mục mới.

~~~bash
python -m ops.phase_b_session capture data/phase-b/stream-001 --seconds 3600
python -m ops.capture_quality data/phase-b/stream-001
python -m ops.phase_b_session replay data/phase-b/stream-001 --output data/phase-b/replay-001
~~~

- `capture` chỉ dùng một WebSocket BTC và ETH. Quan sát ngay sau đăng ký rồi mỗi 300 giây.
  Đổi tệp sau 50.000 sự kiện, giới hạn mặc định hai triệu sự kiện gồm chỗ cho lỗi cuối.
  Dùng `--max-events` và `--part-events` trước khi thu theo dung lượng trống và tốc độ đã đo.
  Kiểm tra `observed_ms`, `feed_window`, `coverage` và `observations`. Phiên một giờ cần ít nhất
  3.600.000 ms và 12 lượt quan sát cho từng mã. Mỗi lượt cần báo giá theo sau.
- Cách ly phiên khi thiếu dữ liệu, mất kết nối, vượt ngân sách, thiếu tệp hoặc thiếu biên nhận.
  Khoảng im lặng trên 15 giây ở một mã bị chặn để kiểm tra chất lượng. Khoảng này tự nó
  chưa chứng minh mạng đã ngắt. Bước nhảy ID dương được phép. Không nối lại nguồn bị ngắt.
- `replay` đọc các tệp theo thứ tự nhận, giữ vị thế mở và phần đã chốt qua lần đổi tệp.
  Kết quả nằm trong `report.json`. Xem đủ 24 sổ của 2, 10, 50 và 100 USDT, hai nhánh cùng
  chính sách, phí tăng thêm 0, 6 và 12 điểm cơ bản. So `result_hash` khi dựng lần nữa trong
  thư mục khác. Mỗi `checkpoint.json` ghi chi tiết giao dịch, trạng thái funding và sổ.
- Nếu tiến trình **phát lại** dừng, giữ nguyên đầu vào cùng toàn bộ thư mục kết quả.
  Chạy lại đúng lệnh `replay` với `--resume`. Chương trình kiểm tra lại từng sổ hoàn tất,
  phát lại sổ dang dở từ sự kiện đầu trong thư mục mới và giữ `unfinished-*` để điều tra.
  Sổ đã cam kết bị sai sẽ chặn kết quả. Không ghi tiếp vào SQLite đang dở.
- `reconciled=true` chỉ xác nhận tiền và khôi phục. Hai nhánh giống nhau kiểm tra tính lặp lại.
  Dữ liệu công khai hiện chưa xác minh quyết toán funding. Không dùng để kết luận hiệu quả
  kinh tế, tự thăng hạng mô hình hoặc bật giao dịch thật.

### Chẩn đoán theo lô riêng

Có thể kiểm tra 6 lô độc lập, mỗi lô 10 phút (mỗi lô dưới
`max_events` 50 000; nếu một lô báo `capture_event_budget_exhausted`, chạy lại với lô ngắn hơn
ở thư mục mới):

```bash
python deploy/phase-b/capture_hour.py --run data/phase-b/hour-001 --batches 6 --batch-seconds 600
```

`summary.json` ghi mã thoát, trạng thái, số báo giá và lý do chặn từng lô.
`gaps.jsonl` ghi khoảng trống giữa các lô có đủ thời điểm nhận. Mã thoát 1 khi có lô
bị cách ly. Nếu có lỗi, xem thêm `batch-NNN.quality.json` và `batch-NNN.capture.log`.

### Kiểm tra đủ lô ở bốn mức vốn

Chạy từ gốc repo cho dữ liệu mới thu bằng phiên bản này.

```bash
python deploy/phase-b/capital_levels.py --run data/phase-b/hour-001 --output data/phase-b/levels-001 --expected-batches 6
```

Mỗi lô có sổ riêng cho 2, 10, 50 và 100 USDT. Với `--expected-batches`, mã thoát 0 yêu cầu
đủ đúng số lô, đúng mã băm cohort từ bản ghi thu, hai tiến trình thành công, dữ liệu đạt
kiểm tra lại và tất cả mức vốn đối soát đạt. Xem `all_batches_verified` và `blocking_reasons`.
Nếu bỏ tùy chọn, lệnh chỉ chẩn đoán các lô đọc được, kể cả dữ liệu cũ thiếu mã băm trong
tóm tắt. Khi đó `all_reconciled` chỉ áp dụng cho những lô đã phát lại và
`all_batches_verified` luôn là false.

Mỗi lô tạo sổ mới. Sáu lô đạt vẫn chưa xác nhận một giờ liên tục.
Không cộng PnL, drawdown hoặc vốn chiếm dụng giữa các lô.

## Bước 3 · dịch vụ paper sau khi đủ điều kiện và được phép

Chỉ dùng phần này sau khi có xác nhận riêng cho thử nghiệm dài hạn theo
[điều kiện bàn giao](../../docs/reviews/phase-b/reproduce-on-host.md). Dùng thư mục
và cơ sở dữ liệu mới, tách biệt với dữ liệu vận hành.

Dịch vụ paper chính thức dùng một tài khoản, mặc định 100 USDT, giữ nguyên cấu hình rủi ro.
Dùng hướng dẫn [Linux](../../docs/LINUX_DEPLOYMENT.md) hoặc [Windows](../../docs/WINDOWS_SETUP.md).
Chỉ khởi động sau khi đã đối chiếu đường dẫn SQLite và xác nhận không có scanner thứ hai.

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

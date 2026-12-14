# Giai đoạn B · Chạy lại trên máy đủ điều kiện

Ghi SHA của bản đã duyệt trước khi thử. Dùng checkout riêng trên máy truy cập được Binance USD-M công khai. Không chạy dịch vụ production trong checkout. Giữ máy thức trong khoảng đo cần kiểm tra. Không tạo khóa API, không sao chép .env, không chuyển vùng hoặc dùng proxy để bỏ qua chặn của sàn.

## Linux: kiểm tra và lấy lô thử

Cài thêm `pytest` cho cả Linux và Windows vì ba bộ kiểm toán dùng lại mã kiểm thử. Nếu chạy toàn bộ pytest, dùng một tiến trình kiểm thử tách biệt với cấu hình mặc định. Các ca huấn luyện trên dữ liệu giả lập cần cờ mặc định. Giữ cờ tắt huấn luyện và thăng hạng trong phiên thu dữ liệu bên dưới.

Các lệnh sau chạy trong checkout mới. Chọn Python 3.10–3.13 và chỉ dùng GitHub, kho thư viện, dữ liệu công khai của sàn. Dữ liệu nằm trong thư mục bị Git bỏ qua.

~~~bash
set -euo pipefail
git fetch origin
git switch --detach "${PHASE_B_REF:-origin/main}"
git rev-parse HEAD
git diff --stat fb21e5d..HEAD
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt pytest
python -m pip check

export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false
export PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=true
export LEARNING_AUTO_TRAIN=false LEARNING_AUTO_PROMOTE=false META_LABEL_AUTO_TRAIN=false
export ECONOMIC_AUTO_TRAIN=false ECONOMIC_AUTO_PROMOTE_SHADOW=false
export ACTIVE_LEARNING_TRAINING_ENABLED=false
umask 077
mkdir -p data/phase-b
run=$(mktemp -d data/phase-b/host.XXXXXX)
export LEARNING_DB_PATH="$PWD/$run/paper.db"
python deploy/phase-b/check_env.py --ws-seconds 10 --output "$run/environment.json"
python -m tests.a2_a1_acceptance > "$run/a1.json"
python -m tests.a2_phase_a_audit > "$run/phase-a.json"
python -m tests.a2_money_audit > "$run/money.json"
python -m portfolio_research capture --symbols BTC/USDT ETH/USDT --seconds 60 --output "$run/preflight"
python -m ops.capture_quality "$run/preflight" | tee "$run/preflight.quality.json"
~~~

Trước khi chạy tiếp, xác minh tiến trình thử còn sống khi ngắt terminal, đồng hồ đã đồng bộ và không có scanner khác. Probe dùng cùng route public của trình thu và bắt đầu đo sau khi gửi đăng ký. Probe 10 giây không thay lô thật 60 giây. Kiểm tra báo giá cho cả hai mã, thứ tự thời gian, rule hợp đồng còn hiệu lực, `replay_input_only` và `blocking_reasons=[]`. Code thoát 0 của capture không đủ. Chỉ khi đủ bằng chứng mới chạy:

~~~bash
python deploy/phase-b/capture_hour.py --run "$run/hour" --symbols BTC/USDT ETH/USDT --batches 6 --batch-seconds 600
~~~

Đo tốc độ sự kiện từ lô thử để chọn kích thước nhỏ hơn nếu có nguy cơ vượt 50.000 sự kiện/lô. Khi chạm trần, giữ lô gốc và thử cấu hình chia lô ngắn hơn trong thư mục mới; không thay tham số giao dịch. Kiểm tra thời lượng quan sát thực, không lấy 6 × 600 giây làm bằng chứng phủ liên tục. Đối chiếu dấu thời gian đầu/cuối, gaps.jsonl, reconnect, lỗi HTTP, timeout, độ trễ và dung lượng. Nếu không có bằng chứng nào thì ghi chưa đo, không ghi 0. Đối chiếu riêng nguồn funding và mark; dữ liệu bookTicker hoặc trạng thái `replay_input_only` không chứng minh đã quyết toán funding.

## Windows: cùng kiểm tra, chỉ khởi động trên checkout riêng

Trong PowerShell tại checkout riêng đã khóa SHA, chọn thư mục mới và kiểm tra mã thoát sau từng lệnh. Không dùng thư mục hoặc database của scanner đang chạy.

~~~powershell
py -3.12 -m venv .venv
if ($LASTEXITCODE) { throw "Virtual environment creation failed" }
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt pytest
if ($LASTEXITCODE) { throw "Install failed" }
& $py -m pip check
if ($LASTEXITCODE) { throw "Dependencies failed" }
$env:SCANNER_SKIP_DOTENV = "1"
$env:NTFY_ENABLED = "false"
$env:PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH = "true"
@("LEARNING_AUTO_TRAIN","LEARNING_AUTO_PROMOTE","META_LABEL_AUTO_TRAIN","ECONOMIC_AUTO_TRAIN","ECONOMIC_AUTO_PROMOTE_SHADOW","ACTIVE_LEARNING_TRAINING_ENABLED") | ForEach-Object { Set-Item -Path "Env:$_" -Value "false" }
$run = New-Item -ItemType Directory -Path ("data\phase-b\host-" + (Get-Date -Format "yyyyMMdd-HHmmss-fff"))
$db = Join-Path $run.FullName "paper.db"
$env:LEARNING_DB_PATH = $db
.\ops\windows.ps1 -Action Status
$running = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%.exe'" | Where-Object { $_.CommandLine -match 'ops\.local_system|ops[\\/]service\.py|agent_wave_tracker\.py|portfolio_research|\bmain\.py\b' } | Select-Object ProcessId)
if ($running.Count) { $running; throw "Scanner process found; do not start another" }
& $py deploy/phase-b/check_env.py --ws-seconds 10 --output (Join-Path $run.FullName "environment.json")
if ($LASTEXITCODE) { throw "Environment gate failed" }
foreach ($m in "a2_a1_acceptance","a2_phase_a_audit","a2_money_audit") {
  & $py -m "tests.$m" | Set-Content -Encoding utf8 (Join-Path $run.FullName "$m.json")
  if ($LASTEXITCODE) { throw "Audit failed: $m" }
}
$sample = Join-Path $run.FullName "preflight"
& $py -m portfolio_research capture --symbols BTC/USDT ETH/USDT --seconds 60 --output $sample
if ($LASTEXITCODE) { throw "Capture failed" }
& $py -m ops.capture_quality $sample
if ($LASTEXITCODE) { throw "Capture is not eligible" }
~~~

Bộ kiểm tra đọc PID qua PowerShell trên Windows. Nếu không truy vấn được, dừng ở `scanner_status_unknown`. Khi gặp `clock_uncertain`, kiểm tra lại mạng và đồng bộ giờ rồi đo lại. Bộ kiểm tra tính cả sai số do thời gian đi và về, tối đa ba lần đo. Nếu gate 60 giây đạt như trên Linux, chạy `& $py deploy/phase-b/capture_hour.py --run (Join-Path $run.FullName "hour") --symbols BTC/USDT ETH/USDT --batches 6 --batch-seconds 600`. Kiểm tra wake/sleep, cửa sổ cập nhật và dung lượng: terminal đóng không được làm dừng quá trình cần đo.

## Bước 3: điểm dừng và đường dịch vụ chính thức

- Chỉ khởi động khi nguồn 60 phút đã qua đối chiếu chất lượng, có kế hoạch thu các chỉ số chưa có, máy giữ được phiên và bước đối soát bốn sổ đã được xác minh. Dùng một nguồn capture chung; không chạy bốn scanner. Không dùng capture thay thế cho dịch vụ paper.
- [Hướng dẫn dịch vụ Linux](../../LINUX_DEPLOYMENT.md) dùng systemd, chỉ áp dụng trên VPS riêng chưa có phiên production cùng tên. Ghi file cấu hình riêng cho dịch vụ với các cờ an toàn ở trên, mới hoàn toàn về database/log/model, không dùng mô hình mới, giữ R3 tạm hoãn. Chạy preflight dịch vụ trước; hệ thống có PID, có báo giá, log tiến độ và số dư đối chiếu mới tính là chạy. Kiểm tra `sudo systemctl status crypto-scanner --no-pager`; dừng có kiểm soát `sudo systemctl stop crypto-scanner`.
- [Hướng dẫn Windows](../../WINDOWS_SETUP.md) dùng `.\ops\windows.ps1 -Action Check -Database $db -NoNotifications` và, **sau khi được phép qua các gate**, `.\ops\windows.ps1 -Action Start -Database $db -NoNotifications`. Ghi trạng thái bằng `.\ops\windows.ps1 -Action Status`, kiểm tra log scanner/báo giá vì dashboard không chứng minh scanner tiến triển, và dừng bằng `.\ops\windows.ps1 -Action Stop`. Tách riêng khối `Start` khỏi script preflight, không tự khởi động.
- Python `deploy/phase-b/capital_levels.py` của #180 chỉ là đối chiếu **theo lô**. Không có sổ liên tục xuyên lô trong đường này: mỗi lô dựng lại các tài khoản 2/10/50/100 USDT. Dùng [kiểm tra đủ lô](../../../deploy/phase-b/README.md) với `--expected-batches 6` cho lượt sáu lô mới. Khi thiếu tùy chọn này CLI có thể trả 0 dù bỏ qua lô cách ly. Kiểm tra thêm vùng có dữ liệu theo từng mã và các khoảng trống. Không cộng PnL, số vị thế, drawdown hoặc USDT·giờ của các lượt có vốn reset thành kết quả 24/72 giờ. Cần một đường replay liên tục giữ sổ riêng từng mức và ghi nhận khoảng trống thật, hoặc dịch vụ chính thức hỗ trợ 4 sổ trên một luồng, trước khi nghiệm thu so sánh chính thức.
- Trong phiên thật, giữ tham số cố định, không thay đổi lịch sử, không hạ cổng. Đối soát mỗi sổ trong 0,000001 USDT và thử restart trong môi trường mô phỏng tách riêng. Nếu lệch tiền, ngừng cấp vốn paper, giữ SQLite, WAL và log, báo Thái và Agent 2. Không gửi lệnh thật. Chỉ đặt các mốc 6/24/72 giờ khi đã xác nhận thực tế thời điểm bắt đầu và thời gian chạy.

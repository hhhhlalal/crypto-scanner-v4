# Giai đoạn B · Chạy lại trên máy đủ điều kiện

Ghi SHA của bản đã duyệt trước khi thử. Dùng checkout riêng trên máy truy cập được Binance USD-M công khai. Không chạy dịch vụ production trong checkout. Giữ máy thức trong khoảng đo cần kiểm tra. Không tạo khóa API, không sao chép .env, không chuyển vùng hoặc dùng proxy để bỏ qua chặn của sàn.

## Kiểm tra trên Linux và lấy lô thử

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

Kiểm tra cả hai mã có báo giá sau quan sát, đúng thứ tự thời gian, `status=replay_input_only` và `blocking_reasons=[]`. Sau lô kiểm tra này, dùng **một phiên v2** để thử việc đổi tệp. Mỗi bước phải trả 0.

~~~bash
python -m ops.phase_b_session capture "$run/short" --seconds 60 --part-events 1000
python -m ops.capture_quality "$run/short" | tee "$run/short.quality.json"
python -m ops.phase_b_session replay "$run/short" --output "$run/short-books"
~~~

Xem [điều kiện chuyển bước](#đối-chiếu-phiên-v2) trước khi thử một giờ. Giữ máy thức và còn đủ dung lượng.

~~~bash
python -m ops.phase_b_session capture "$run/hour" --seconds 3600
python -m ops.capture_quality "$run/hour" | tee "$run/hour.quality.json"
python -m ops.phase_b_session replay "$run/hour" --output "$run/hour-books"
python -m ops.phase_b_session replay "$run/hour" --output "$run/hour-books" --resume
python -m ops.phase_b_session replay "$run/hour" --output "$run/hour-check"
cmp "$run/hour-books/report.json" "$run/hour-check/report.json"
~~~

## Kiểm tra trên Windows trong checkout riêng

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

Bộ kiểm tra đọc PID qua PowerShell trên Windows. Nếu không truy vấn được, dừng ở `scanner_status_unknown`. Khi gặp `clock_uncertain`, kiểm tra lại mạng và đồng bộ giờ rồi đo lại. Bộ kiểm tra tính cả sai số do thời gian đi và về, tối đa ba lần đo.

Thử phiên v2 ngắn sau khi lô kiểm tra 60 giây đạt. Dùng cùng cửa sổ PowerShell với các biến đã đặt ở trên.

~~~powershell
$short = Join-Path $run.FullName "short"
& $py -m ops.phase_b_session capture $short --seconds 60 --part-events 1000
if ($LASTEXITCODE) { throw "Short capture failed" }
& $py -m ops.capture_quality $short
if ($LASTEXITCODE) { throw "Short session failed quality checks" }
& $py -m ops.phase_b_session replay $short --output (Join-Path $run.FullName "short-books")
if ($LASTEXITCODE) { throw "Short replay failed" }
~~~

Đọc [điều kiện chuyển bước](#đối-chiếu-phiên-v2) trước khi chạy đoạn thử một giờ.

~~~powershell
$hour = Join-Path $run.FullName "hour"
$books = Join-Path $run.FullName "hour-books"
$check = Join-Path $run.FullName "hour-check"
& $py -m ops.phase_b_session capture $hour --seconds 3600
if ($LASTEXITCODE) { throw "Hour capture failed" }
& $py -m ops.capture_quality $hour
if ($LASTEXITCODE) { throw "Hour session failed quality checks" }
& $py -m ops.phase_b_session replay $hour --output $books
if ($LASTEXITCODE) { throw "Hour replay failed" }
& $py -m ops.phase_b_session replay $hour --output $books --resume
if ($LASTEXITCODE) { throw "Ledger verification failed" }
& $py -m ops.phase_b_session replay $hour --output $check
if ($LASTEXITCODE) { throw "Independent replay failed" }
$first = Get-FileHash (Join-Path $books "report.json") -ErrorAction Stop
$second = Get-FileHash (Join-Path $check "report.json") -ErrorAction Stop
if ($first.Hash -ne $second.Hash) { throw "Reports differ" }
~~~

## Đối chiếu phiên v2

1. Với lượt ngắn, cần `observed_ms >= 60000`, đủ cả BTC và ETH, có báo giá sau từng quan sát, `status=replay_input_only` và `blocking_reasons=[]` ở **bước kiểm tra dữ liệu**. Mở `short-books/report.json` để kiểm tra đủ 24 sổ, `reconciled=true` và từng `restart.ok=true`. Ước lượng dung lượng và thời gian phát lại từ lượt ngắn. Xem [ngân sách sự kiện và cách khôi phục](../../../deploy/phase-b/README.md#một-phiên-liên-tục-nhiều-tệp).
2. Với lượt một giờ, cần `observed_ms >= 3600000`, đủ 12 lượt quan sát mỗi mã, cùng các điều kiện trên. Hai lần dựng độc lập phải cho cùng báo cáo. So `reopened_balance_usdt`, số lệnh, lý do từ chối, chi phí, trạng thái funding và vị thế chưa đóng ở từng sổ. Hai chính sách giống nhau kiểm tra tính lặp lại. Có thể có 0 lệnh.
3. `blocking_reasons` ở **báo cáo phát lại** còn nêu lý do chưa thể đánh giá kinh tế, kể cả khi sổ khớp. Giữ `eligible_for_economic_evidence=false`. Báo giá bookTicker chưa xác minh giá đánh dấu và quyết toán funding.
4. Nếu mất kết nối hoặc ngủ máy trong lúc thu, giữ thư mục lỗi và bắt đầu phiên khác. `--resume` chỉ khôi phục phát lại từ đầu vào còn toàn vẹn. Nếu sổ lệch, dừng và giữ cả SQLite, WAL và nhật ký. Không cộng sáu lô độc lập thành một giờ liên tục.

## Bước 3 · Điểm dừng và dịch vụ chính thức

- Chỉ khởi động khi nguồn 60 phút đã qua đối chiếu chất lượng, có kế hoạch thu các chỉ số chưa có, máy giữ được phiên và bước đối soát bốn sổ đã được xác minh. Dùng một nguồn capture chung; không chạy bốn scanner. Không dùng capture thay thế cho dịch vụ paper.
- [Hướng dẫn dịch vụ Linux](../../LINUX_DEPLOYMENT.md) dùng systemd, chỉ áp dụng trên VPS riêng chưa có phiên production cùng tên. Ghi file cấu hình riêng cho dịch vụ với các cờ an toàn ở trên, mới hoàn toàn về database/log/model, không dùng mô hình mới, giữ R3 tạm hoãn. Chạy preflight dịch vụ trước; hệ thống có PID, có báo giá, log tiến độ và số dư đối chiếu mới tính là chạy. Kiểm tra `sudo systemctl status crypto-scanner --no-pager`; dừng có kiểm soát `sudo systemctl stop crypto-scanner`.
- [Hướng dẫn Windows](../../WINDOWS_SETUP.md) dùng `.\ops\windows.ps1 -Action Check -Database $db -NoNotifications` và, **sau khi được phép qua các gate**, `.\ops\windows.ps1 -Action Start -Database $db -NoNotifications`. Ghi trạng thái bằng `.\ops\windows.ps1 -Action Status`, kiểm tra log scanner/báo giá vì dashboard không chứng minh scanner tiến triển, và dừng bằng `.\ops\windows.ps1 -Action Stop`. Tách riêng khối `Start` khỏi script preflight, không tự khởi động.
- Python `deploy/phase-b/capital_levels.py` của #180 chỉ là đối chiếu **theo lô**. Không có sổ liên tục xuyên lô trong đường này: mỗi lô dựng lại các tài khoản 2/10/50/100 USDT. Dùng [kiểm tra đủ lô](../../../deploy/phase-b/README.md) với `--expected-batches 6` cho lượt sáu lô mới. Khi thiếu tùy chọn này CLI có thể trả 0 dù bỏ qua lô cách ly. Kiểm tra thêm vùng có dữ liệu theo từng mã và các khoảng trống. Không cộng PnL, số vị thế, drawdown hoặc USDT·giờ của các lượt có vốn reset thành kết quả 24/72 giờ. Dùng phiên v2 ở trên để kiểm tra bốn mức vốn trên cùng một luồng.
- Trong phiên thật, giữ tham số cố định, không thay đổi lịch sử, không hạ cổng. Đối soát mỗi sổ trong 0,000001 USDT và thử restart trong môi trường mô phỏng tách riêng. Nếu lệch tiền, ngừng cấp vốn paper, giữ SQLite, WAL và log, báo Thái và Agent 2. Không gửi lệnh thật. Chỉ đặt các mốc 6/24/72 giờ khi đã xác nhận thực tế thời điểm bắt đầu và thời gian chạy.

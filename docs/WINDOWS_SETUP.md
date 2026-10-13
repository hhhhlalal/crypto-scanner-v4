# Chạy Crypto Scanner trên Windows

Hướng dẫn này áp dụng cho `4.0.0-alpha.32-p8-sizing-correctness`, đối chiếu các
ghi chú P3–P8 và changelog trong `docs/`. Các lệnh dưới đây chạy từ thư mục repo.

CLI cohort/replay, registry P9–P11 và router shadow được mô tả ở
[P9_P11_RESEARCH.md](P9_P11_RESEARCH.md). Checkpoint mới vẫn chưa có funding
settlement/forward trưởng thành hoặc pilot; không bật live trading. Các số đo
runtime dưới đây là lịch sử setup, không xác nhận bot đang chạy sau cập nhật.

## Bật, kiểm tra và dừng

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Check
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Start
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Status
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Stop
```

`ExecutionPolicy Bypass` chỉ áp dụng cho tiến trình PowerShell của lệnh này;
không thay đổi policy của Windows hoặc tài khoản. Launcher dùng Python trong
`.venv`, bật UTF-8 và chạy ẩn. Không cần activate virtualenv.

Các trang local:

- Training và trạng thái: <http://127.0.0.1:8766/ml>
- Research/PWA: <http://127.0.0.1:8766/research>
- Wave Tracker: <http://127.0.0.1:8766/>

Launcher chạy scanner liên tục và dashboard trong một tiến trình. Scanner sở
hữu các worker quote, derivative observer và paper execution; dashboard không
tạo thêm các worker này. Auto-scalp trên dashboard bắt đầu ở trạng thái tắt,
có thể bật bằng thao tác UI khi cần. Không mở thêm `main.py`, `training_app.py`
hoặc `agent_web_app.py` cùng database khi launcher đang chạy.

`Status` xác nhận tiến trình quản lý, HTTP và kết nối SQLite. Một HTTP health
thành công chưa xác nhận scanner hoàn tất vòng quét: kiểm tra log có dòng
`Hoàn tất chu kỳ quét` và số coin lớn hơn 0, cùng telemetry trên trang Research.
Log stdout/stderr và PID được lưu dưới `.setup/local-runtime/`.

`Stop` gửi yêu cầu dừng, chờ scanner đóng kết nối và dashboard giải phóng port.
Nếu dừng quá thời hạn, lệnh báo lỗi và giữ tiến trình để kiểm tra log.
Launcher không đăng ký startup, Windows service hay lịch chạy sau khi reboot.
Sau khi khởi động lại máy, chạy `Start`.

## Cấu hình đã chuẩn bị

- Python 3.13.16, dependency trong `requirements.txt`, `tzdata` và pytest đã cài
  trong `.venv`. Interpreter của workspace trỏ tới virtualenv này.
- Giữ cấu hình và dữ liệu hiện có; bổ sung các giá trị thiếu trong `.env`:
  `TRADING_MODE=HYBRID`, `LEARNING_MODE=paper`, web `127.0.0.1:8766`,
  `AI_REVIEW_MODE=shadow`, live prices bật.
- Bật derivative observer cho Binance production, chu kỳ 60 giây, tối đa 5
  symbol. Observer chỉ ghi dữ liệu quan sát.
- Áp dụng giới hạn quote 2000 ms, queue 2048, batch 64, metrics 5 giây,
  `TA_WORKERS=1`, training 1 thread, scalp tối đa 10 symbol và spread tối đa
  10 bps.
- FVG/VWAP bật; execution tape, taker-flow research và Adaptive Governance tắt.
  Tape cần phiên SCALP_ONLY/database riêng theo `P4_DATA_INTEGRITY.md`.
- Danh sách focus hiện có (BTC/USDT, ETH/USDT, SOL/USDT, PAXG/USDT) đã lưu
  qua API để worker realtime theo dõi ngay cả khi chưa có paper plan. Có thể
  chỉnh danh sách này trên Wave Tracker; phạm vi quét toàn bộ vẫn giữ nguyên.
  Worker execution chỉ đăng ký bookTicker cho paper plan đang hoạt động và
  được bộ khớp bid/ask xử lý. Plan WAVE dùng xác nhận bằng nến vẫn theo
  lifecycle hiện có; các coin chỉ dùng để hiển thị không tạo tải khớp lệnh.

Các khóa, topic và thiết lập có sẵn trong `.env` được giữ nguyên. Khi muốn chạy
mà không gửi push notification:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\windows.ps1 -Action Start -NoNotifications
```

Flag này chỉ ảnh hưởng lần khởi động đó. Nếu hệ thống đã chạy, cần `Stop` rồi
`Start` để thay đổi môi trường của tiến trình. `Status` hiển thị flag của lần
khởi động được quản lý.

Daily learning do scanner quản lý theo cấu hình `LEARNING_DAILY_HOUR_UTC` và
`LEARNING_DAILY_MINUTE_UTC`; mặc định 00:15 UTC tương ứng 07:15 Việt Nam.

`TA_WORKERS=1` ưu tiên khả năng phản hồi khi tính TA. Benchmark offline 12 jobs
trên dữ liệu thật cho độ trễ đọc SQLite p95 khoảng 87 ms với 1 worker, so với
712–987 ms với 4 workers; thời gian tính TA chậm hơn khoảng 18%. Đây là phép
đo nhỏ, dùng ba symbol lặp lại, không phải thời gian quét toàn bộ thị trường.
Receipt: `.setup/benchmark_ta_workers.json`.

## Dữ liệu và kiểm chứng sau nâng cấp

Archive database đã tạo bằng `learning_cli.py archive-data` và kiểm chứng bằng
`verify-archive`, bao gồm checksum, schema, integrity và số hàng. Archive nằm
trong `data/archives/`; receipt tại `.setup/upgrade-archive-verification.json`.
`.env`, model/registry/artifact và dependency/version được sao lưu có checksum
tại `.setup/upgrade-runtime-backup-*/`.

Các báo cáo feedback, economic-forward, active-learning, drift và trạng thái
research/governance đã cập nhật; kết quả ở `.setup/readiness/`. Không cần xóa,
reset, bootstrap hay prune database để dùng phiên bản này.

Hiện chưa có model ML đạt gate để kích hoạt. Economic model còn thiếu số fill
và thời gian quan sát; scalp research còn thiếu mẫu trưởng thành. Hệ thống chạy
paper và tiếp tục thu thập dữ liệu; trạng thái `not_started` hoặc
`no_compatible_active_model` ở các phần tương ứng là đúng. Không dùng `--force`
hoặc giảm gate chỉ để làm dashboard hiển thị model hoạt động.

Số liệu lịch sử của phiên tối 12/10/2026, trước khi đổi `TA_WORKERS`: các vòng
quét 716–717 cặp chấm điểm được 714–715 cặp, còn 2 lỗi dữ liệu. Vòng khởi động
mất 979,42 giây; hai vòng cần tính lại TA mất 747,84 và 727,31 giây; một vòng
không đổi nến dùng cache mất 71,53 giây. Thời gian thay đổi theo số symbol,
nến mới và tải máy.

Phiên chạy với `TA_WORKERS=1` bắt đầu lúc 00:18 ngày 13/10/2026, giờ Việt Nam.
Vòng đầu hoàn tất lúc 00:30:34: chấm điểm 715 cặp trong 703,12 giây, còn 2
lỗi dữ liệu. Khi tính TA, dashboard có thể mất khoảng 20–30 giây để tổng hợp
lại dữ liệu học; health và giá realtime vẫn cập nhật. Đọc telemetry thực tại
`.setup/setup-readiness.json` cùng log trong `.setup/local-runtime/`. Lúc
khởi động, observer có thể ở trạng thái `idle` cho tới khi TA có dữ liệu.
Telemetry execution có thể chưa có quote khi không có paper plan cần theo dõi.

Worker thử lại việc đọc watchlist/lưu thống kê khi
SQLite tạm thời bận, giữ danh sách đăng ký hiện tại và không dừng scanner vì
lỗi thống kê. Lỗi xử lý lệnh vẫn dừng execution; cleanup đóng các worker và
kết nối trước khi trả lại lỗi gốc. Scorer sử dụng đúng trường `risk_flags`
để giữ các mức phạt rủi ro vốn hóa khi chấm điểm lại sau derivatives.

Việc đọc funding được giới hạn theo contract và khoảng thời gian cần dùng;
các alias được gộp và sắp theo thời gian. Đối chiếu hai tập dữ liệu vận hành
(195 và 645 bản ghi) cho 0 sai khác kết quả tính funding, đồng thời giảm dữ
liệu phải đọc từ SQLite.

Kiểm chứng HTTP đã qua 9 trang/API. 176 kiểm thử cuối đợt về live prices,
execution, risk, performance, khóa SQLite, cleanup và funding được đối chiếu
tại `.setup/readiness/setup-regression-final.xml`. HTTP thành công và
benchmark offline không thay thế việc xác nhận scanner hoàn tất vòng quét.

Benchmark P3 offline trên máy này, 500 quote mỗi scenario:

| Roundtrip (ms) | p50 | p95 | p99 |
|---|---:|---:|---:|
| Không tape | 10.940 | 18.521 | 26.426 |
| Bật tape | 17.464 | 28.476 | 45.075 |

Receipt: `.setup/benchmarks/alpha32-windows*.json`. Đây là phép đo tổng hợp với
SQLite tạm, chưa đại diện tải scanner/training hoặc độ trễ sàn thực tế.

Nếu cần cài lại dependency, dùng interpreter đã chuẩn bị:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 -m pip check
```

Các hướng dẫn apt/systemd trong `LINUX_DEPLOYMENT.md` dành cho Ubuntu server.

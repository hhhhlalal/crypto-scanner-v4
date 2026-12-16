# Nghiên cứu P9–P11: checkpoint và cách chạy

Đối chiếu ngày 13/10/2026 (Việt Nam), trên nền
`4.0.0-alpha.32-p8-sizing-correctness`. Tiến độ và kết quả kiểm chứng ở
[p8-p11-implementation.md](p8-p11-implementation.md). Đây là công cụ paper/replay
và shadow: single-entry, không DCA; chưa có bằng chứng kinh tế đủ để bật pilot.

## Dữ liệu và khóa nghiên cứu

- `learning/research/cohort.py` audit SQLite chỉ đọc và khóa JSONL theo thứ tự
  nhận. Không sort lại arrival để sửa timestamp. `as_of_ms` của audit là nhãn
  snapshot; cutoff cohort được kiểm tra riêng.
- `learning/research/economic_portfolio.py` chạy baseline/candidate vào DB mới độc lập,
  dùng allocator/matcher P8. Scenario base, thêm 6 và 12 bps roundtrip tạo sáu
  ledger; stress giữ latency/depth đã đăng ký. Report khóa config, chi phí,
  engine, cohort, branch policies, ledger và report hashes.
- `learning/economics/evidence.py` đối chiếu funded ledger, tiền/phí/equity,
  drawdown/CVaR và bootstrap ghép cặp theo daily blocks. Sàn mặc định: 200
  positions đã đóng mỗi nhánh, 30 ngày quan sát, 30 blocks; moving blocks mặc
  định dài 7 ngày.
  CI điều chỉnh theo ngân sách thử nghiệm; khoảng cải thiện và utility tuyệt
  đối phải đạt gate cùng stress. Brier tốt không thay gate tiền.
- `learning/research/experiment_matrix.py` giữ registration, kết quả và báo cáo bất biến,
  kể cả blocked/failed. Holdout/forward phải khóa cửa sổ tương lai trước khi
  bắt đầu. Candidate selection không chứng nhận chiến lược đã đạt gate.
  Interaction/covariance là diagnostics, không tự thay sizing hay risk caps.
- `learning/capture/market_producers.py` quan sát ba phương pháp, LONG/SHORT, kể cả
  rejected/missing; dùng nến đóng và telemetry có TTL. `learning/capture/market_router.py`
  chọn một candidate hoặc ABSTAIN, yêu cầu evidence phù hợp scope và financial
  binding hiện tại được chuẩn bị ngoài đường xử lý quote.
- `ops/research_capture.py` thu dữ liệu Binance USD-M công khai qua collector
  không có credentials, vào thư mục mới. Nó giữ quote theo từng symbol, coverage,
  gaps, shadow receipt và cohort; không tạo allocation. Capture này được ghi
  `observed_feed`, **không** tự chứng nhận prospective economic validation.

Funding lịch sử hiện là diagnostics. Funded ledger còn dùng ước tính của runtime;
`runtime_funding_is_context_estimate` chặn evidence khi có funded fills. Không
xóa blocker, đổi provenance hoặc sửa hash để biến fixture thành bằng chứng.

## CLI trên Windows

Chạy từ repo root với Python trong `.venv`. Tạo đường dẫn mới mỗi lượt; capture,
freeze, replay và file report không ghi đè artifact đã tồn tại.

```powershell
$researchStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$researchRoot = Join-Path '.setup' "research-$researchStamp"
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --help
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot list
```

`list` trên registry chưa tồn tại trả về rỗng, không tạo thư mục. Audit một bản
sao database đã phục hồi; ví dụ dưới dùng checkpoint đã chuẩn bị trên máy này:

```powershell
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py p8-audit --database .setup/p8-p11/restore-proof.db --checkpoint .setup/p8-p11/checkpoint.json --output "$researchRoot/p8-audit.json"
```

CLI audit không khởi động runtime và không tự quan sát tiến trình; trường
`runtime.running` có thể là `null`. Nếu thiếu sample, latency vẫn là `null`.
Backup được xác minh không làm `operational_evidence_complete` tự đạt.

Lệnh sau thu thử 60 giây cho hai contract, cần Internet và public Binance feed:

```powershell
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py capture --symbols BTC/USDT:USDT ETH/USDT:USDT --seconds 60 --output "$researchRoot/capture"
```

Đầu ra gồm `arrival.jsonl`, `capture-registration.json`, `shadow.db`, `receipt.json`,
`cohort/events.jsonl` và `cohort/manifest.json`. Đọc `receipt.json`: thiếu quote
cho từng symbol, quote sau observation, dữ liệu lỗi hay hết budget được ghi
`incomplete_capture`/blocking reasons. Capture ngắn chỉ kiểm tra plumbing; có
thể chưa có cơ hội accepted hoặc đủ dữ liệu đóng position.

Baseline/candidate JSON là branch policy, không phải tài khoản hay cấu hình sàn.
Các khóa được hỗ trợ: `allowed_method`, `allowed_regime`, `geometry_key`.
Ví dụ hai nhánh cùng policy để kiểm tra tính nhất quán:

```powershell
Set-Content -Encoding UTF8 -LiteralPath "$researchRoot/baseline.json" -Value '{}'
Set-Content -Encoding UTF8 -LiteralPath "$researchRoot/candidate.json" -Value '{}'
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py replay --cohort "$researchRoot/capture/cohort" --baseline "$researchRoot/baseline.json" --candidate "$researchRoot/candidate.json" --output "$researchRoot/replay"
```

`report.json` chứa metrics/ledger/coverage; stdout chỉ chiếu đường dẫn, hash và
coverage. Cohort khóa engine tại capture/freeze. Nếu source hoặc cấu hình SCALP
đã thay đổi, loader từ chối engine cũ: thu/khóa cohort mới cho bản mới, giữ
artifact cũ để audit, không sửa manifest.

Với JSONL có sẵn, `freeze --events ... --contract ... --output ...` khóa input;
contract phải khai báo provenance, cutoff, scope, đầy đủ account/cost/execution
configs và stress. Không dùng template fixture đã giảm risk gates cho research thực.

Registry cần một spec đã khóa trước đánh giá: finite `family_id`, `hypotheses`,
`trial_budget`, baseline/candidate IDs, cửa sổ/horizon, scope, các hash tài chính,
branch policies, thresholds (gồm `min_improvement_usdt > 0`) và stress 6/12 bps.
Không lấy winner rồi sửa spec cùng experiment; failed trial vẫn tiêu ngân sách.
Sau khi chuẩn bị các spec riêng trong thư mục nghiên cứu, các lệnh là:

```powershell
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot register --spec "$researchRoot/spec.json"
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot evaluate --experiment trial --report "$researchRoot/replay/report.json" --stage research
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot select-holdout --experiment trial
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot register-stage --experiment trial --stage holdout --spec "$researchRoot/holdout-spec.json"
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot register-stage --experiment trial --stage forward --spec "$researchRoot/forward-spec.json"
.\.venv\Scripts\python.exe -X utf8 portfolio_research.py --root $researchRoot matrix --output "$researchRoot/matrix.json"
```

`trial` phải khớp `experiment_id` trong spec. Stage spec cần cửa sổ chưa bắt đầu,
capture contract khóa riêng và giữ config/engine/cost/scope/thresholds/branch
policies của parent. Forward đủ điều kiện cần dữ liệu trưởng thành và receipt
xác minh qua trusted recorder; tự tạo JSON receipt hay đăng ký stage không đủ.
CLI không có lệnh promote hoặc bật pilot.

`covariance --input ... --output ...` nhận `returns_by_symbol`, `signed_exposures`,
`as_of_ms`, `horizon_ms`, tùy chọn `shrinkage`/`min_observations`. Chỉ sử dụng
closed returns causal/aligned; đây là báo cáo diagnostics.

## Dashboard và shadow

Đặt `PORTFOLIO_RESEARCH_ROOT` của tiến trình dashboard trỏ tới registry cần đọc.
Research `/research` và GET `/api/v1/portfolio-research` chỉ chiếu kết quả đã lưu;
filters `method`, `regime`, `version`, `stage` không chạy optimizer/replay/evaluate.
POST tới endpoint này bị từ chối. Registry lỗi hiện trạng thái lỗi/blocked thay vì
tạo kết quả đạt. Service worker cache shell, không cache API evidence.

`MARKET_ROUTER_ENABLED=false`, `MARKET_ROUTER_MODE=shadow` là mặc định. Khi được
cấu hình bật shadow trong paper/research riêng, scanner ghi observations và
decisions qua worker nền; không tự gọi pilot allocation. Kiểm tra tài chính và
bootstrap ở bước chuẩn bị evidence; chưa có số đo latency thực để tuyên bố cải thiện.

## Bài học đã kiểm chứng và phần còn mở

Nguồn task: checkpoint `$crypto-company` 13/10/2026 trên nền commit `1b8a184`;
review độc lập: `.setup/company-20261013/push-review/review.md` và XML kèm theo.

| Chủ đề | Nguyên nhân | Sửa đã kiểm chứng | Bằng chứng |
|---|---|---|---|
| Shutdown shadow writer | Hủy task quan sát không dừng thread đang ghi, khiến `close` trả về sớm. | Theo dõi/shield writer, không nhận writer mới khi pending, await writer trước đóng tài nguyên. | Reviewer chạy regression blocking-thread trong nhóm repair: 26 passed. |
| Export cấu hình | ROUTER thêm một singleton làm assertion tổng 39 instances lỗi dù legacy vẫn nguyên. | Giữ kiểm tra đủ 39 legacy pickle addresses, kiểm tra thêm đúng ROUTER và round-trip mọi instance. | Reviewer chạy config package cùng cleanup/integration: 26 passed. |
| Docker/VPS exposure | Build context có thể chứa `.env`; dashboard có paper mutations nhưng publish mọi interface. | Loại secrets khỏi context; publish loopback, hướng dẫn SSH tunnel và checkout research riêng. | Reviewer inspect diff cấu hình; chưa chạy Docker/Linux deployment. |

Cần làm tiếp: funding settlement vào funded ledger; cohort thật đủ coverage,
ablation và backtest ngoài mẫu; holdout/forward khóa trước và trưởng thành;
pilot allocator integration với scope/budget/risk P8; monitoring/rollback và
overhead/SLO thực; build Docker/Linux/systemd và PWA/offline trên thiết bị.
Phiên checkpoint này chưa chạy public capture thực hoặc cohort market backtest mới.
Kiểm thử phần mềm và replay tổng hợp không chứng minh lợi nhuận. Những ghi nhận
này là tài liệu học của dự án, không phải tự động retrain model.

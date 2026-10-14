# Kế hoạch nâng cấp P8–P11 và phân công agent

Ngày lập: **14/10/2026, giờ Việt Nam**. Baseline: commit `9f71b1d`, nhánh
`feat/p9-p11-economic-router`. Đây là kế hoạch thực thi tiếp theo; các gói nâng
cấp dưới đây chưa được triển khai trong lượt lập kế hoạch.

Nguồn: checklist `D:\CryptoScanner_P8_P11_Checklist.md`,
[tiến độ đã kiểm chứng](p8-p11-implementation.md),
[hướng dẫn research](docs/P9_P11_RESEARCH.md),
[quy tắc dự án](AGENTS.md) và [native roles](docs/CODEX_AGENTS.md).
Tech Lead lập phạm vi; Architect kiểm tra phụ thuộc; Reviewer QA rà soát độc lập.
Luồng Curator bị ngắt do giới hạn sử dụng; coordinator tổng hợp tài liệu này.

## 1. Điểm xuất phát và việc cần ưu tiên

| Phần | Đã có trong baseline | Còn phải làm hoặc nghiệm thu |
|---|---|---|
| P8 | Sizing/risk single-entry, kiểm thử LONG/SHORT, audit và backup/restore đã có bằng chứng. | Nhận diện phiên bản/config thực đã nạp trong runtime; đủ mẫu latency/DB/queue và kiểm tra cùng shadow trên máy đích. |
| P9 | Cohort khóa hash, hai danh mục độc lập, sáu ledger với stress 6/12 bps, metrics và economic gate. | Funding settlement chưa hạch toán vào vốn; cohort thị trường thực, replay tái lập và holdout/forward đủ bằng chứng. |
| P10 | Registry, matrix, interaction và covariance diagnostics, CLI/API/dashboard đọc report. | Sửa khóa stage; runner ablation tính lại indicator từ raw input; các ô method/regime và phân nhóm từ dữ liệu thực. |
| P11 | Producers, causal regime/TTL, router và capture shadow; shutdown chờ writer. | Capture theo registration tương lai; nối trusted recorder; pilot allocator, monitor vận hành, benchmark và kiểm tra thiết bị. |
| Triển khai | Template Windows, Docker/VPS training và loopback dashboard. | Docker build/run, Linux/systemd, volume permissions và PWA/device thực tế. |

Hai lỗi mới được Reviewer tái hiện và phải sửa ở **W02**, trước enrollment chính thức:

1. `register_stage` cho đổi `trial_budget`, `family_id`, `hypotheses` của parent.
   Thử budget 4→1 làm alpha đã hiệu chỉnh đổi 0,0125→0,05.
2. Holdout và forward có thể dùng cùng cửa sổ; chưa có guard tách cửa sổ và
   khoảng cách theo horizon. Cần kiểm tra lại cả artifact đã lưu trong verifier.

Đây là các guard còn thiếu, chưa chứng minh được bypass đầy đủ để bật paper.
Bootstrap seed nằm trong `thresholds` hiện đã được khóa.

Bằng chứng checkpoint trước: **1049 Python passed, 74 subtests passed, 9 Linux
skips; JavaScript 15 passed; toolkit 26 passed**. Reviewer của lượt lập kế hoạch
chạy thêm **8 targeted tests passed** và tái hiện **4 probe thất bại** do guard
chưa có. Không gọi đó là một lượt full suite mới. Artifacts cục bộ:
`.setup/company-20261013/plan-review/review.md`, `targeted.xml`,
`stage-overlap-probe.xml`.

## 2. Vai trò và quyền sở hữu

| Agent / role native | Trách nhiệm cụ thể | Quyền ghi |
|---|---|---|
| `tech_lead` | Chốt mục tiêu, checklist, tiêu chí nghiệm thu; điều chỉnh gói khi bị chặn; kiểm soát dependency và bàn giao. | Chỉ đọc trong vai trò này. |
| `architect` | Chốt hợp đồng funding/capture/ledger, migration, fingerprint, transaction pilot và rollback. | Chỉ đọc; quyết định được Curator ghi sau xác minh. |
| Engineer A — role `engineer` | Funding, funded ledger, ablation, pilot allocator và monitor backend. | Chỉ file được giao cho A theo từng pha. |
| Engineer B — role `engineer` | Registry, capture, raw data, cohort, CLI, matrix, router diagnostics và frontend. | Chỉ file được giao cho B; bàn giao router cho A trước pilot. |
| Engineer C — role `engineer` | Windows runtime receipts, đo latency, benchmark và deployment trên máy đích. | Chỉ file ops/deployment được giao; bàn giao scanner cho A. |
| `reviewer_qa` | Tự đọc diff và chạy kiểm tra; đối chiếu ledger/report, thử lỗi/restart và kiểm tra bằng chứng. | Chỉ artifact/test data tại `.setup/<run>/review/`; không sửa ứng dụng. |
| `knowledge_curator` | Ghi tiến độ, ADR, module map, lệnh vận hành và giới hạn từ kết quả đã kiểm chứng. | Tài liệu/project knowledge được giao sau QA; không sửa global Codex memory hoặc tự train model. |
| Coordinator — thread chính | Tạo/thu kết quả role, kiểm soát scopes, tích hợp, checkout cố định, CI và Git trong quyền được giao. | Tích hợp và Git; không sửa chồng file với Engineer đang làm. |

A/B/C là tên phân công cho các thread dùng cùng role native `engineer`, không
phải ba role mới. Tối đa **3 subagent threads**, không tính coordinator. Không
khởi chạy cả năm role cùng lúc; thu kết quả và đóng thread trước đợt kế tiếp.
Child agents không tự spawn hoặc publish.

## 3. Bảng công việc, phụ thuộc và nghiệm thu

Tất cả gói chưa thực hiện được đặt trạng thái **Chờ**. Các file ghi “mới dự kiến”
chỉ là scope đề xuất; Architect chốt interface trước khi giao writer.

| ID / checklist | Owner duy nhất | Công việc cụ thể | Phụ thuộc | Sản phẩm và điều kiện nghiệm thu |
|---|---|---|---|---|
| **W01 — Thiết kế/baseline**; P9-02/05/09, P10-03/07, P11-07/09 | `architect`; Tech Lead chốt acceptance | Khóa units của utility/CI; hai đồng hồ funding; event/schema; contract đăng ký trước khác manifest thực sau capture; raw lookback; transaction pilot; chính sách late/missing, migration/rollback. | Baseline và review hiện tại. | Interface/spec có version, ma trận failure cases, ownership đã duyệt; không thay source trong pha thiết kế. |
| **W02 — Sửa stage registry**; P9-09, P10-01/07/10 | **B** | Chỉ cho stage đổi các trường hợp lệ; giữ family/budget/hypotheses/thresholds/seed đã khóa. Tách research→holdout→forward theo signal/outcome windows và purge/embargo đã đăng ký. Kiểm lại parent binding và overlap khi đọc artifact cũ. | W01. | Bốn probe của QA chuyển từ fail sang pass; reject đổi budget/family/hypotheses, overlap và window chưa cách đủ horizon; không viết lại artifact cũ để làm chúng hợp lệ. |
| **W03 — Funding vào vốn**; P9-04/05/06/07/08 | **A** | Adapter settlement; cashflow table riêng; hạch toán vào balance/equity từng nhánh. Tách reserve ước tính khỏi chi phí đã trả, giữ phí/slippage đúng một lần, đối chiếu capital reuse. | W01; schema W03a bàn giao sớm cho B. | Fixtures LONG/SHORT, rate âm, known-zero/missing, partial TP, entry/exit đúng boundary, late receipt, duplicate/conflict/restart; sáu ledger đối chiếu được tiền. Chỉ gỡ blocker estimate khi ledger thực sự authoritative. |
| **W04 — Capture prospective và CLI**; P9-01/02/03/09, P11-01/02/04/06 | **B** | Capture nhiều lượt theo cadence/cửa sổ đã khóa; bounded segments, reconnect/resume; mọi cơ hội accepted/rejected/missing và quote từng symbol. Thu đủ raw OHLCV/telemetry/rules/funding/mark context. Nối CLI với trusted recorder chỉ đọc. | W02; phần funding đợi schema W03a. | Contract biết trước cửa sổ; dataset/cohort hash biết sau. Expected counts lấy từ lịch đã đăng ký; gaps/late/clock/missing không bị giấu. Raw/manifest/receipt/registry khớp và bất biến; không đổi tên `observed_feed` thành prospective để vượt gate. |
| **W05 — P8 trên máy đích**; P8-O1…O6 | **C** | Startup receipt PID/boot/loaded commit/engine/config/DB; kiểm tra writer/trials; backup từ snapshot được cung cấp và phục hồi thử; LONG/SHORT theo risk cap; đo queue/DB/quote/matching. | W01; profile paper/research và DB riêng. | Receipt/runtime thực, backup checksum/restore proof; p50/p95/p99 kèm counts, CPU/RAM, stale/backpressure. Thiếu fills hoặc mẫu thì giữ `null`, ghi pending; không nới gate để tạo fill. |
| **W06 — Ablation có tái tính signal**; P10-03/04/07/10 | **A** | Tính lại FVG/VWAP/EMA/volume/flow/entry/stop/TP/exit timing từ raw causal input chung; branch strategy config/hash riêng, account/risk/cost caps chung. Baseline/+A/+B/+A+B dùng ledger độc lập. | W03/W04 và schema raw input đầy đủ. | Tắt indicator thay calculation/geometry phù hợp; thiếu input thì blocked. Không chỉ lọc các trade đã có. Preregister finite hypotheses, giữ failed trials; interaction lấy từ P9, không cộng lợi ích riêng. |
| **W07 — Matrix và diagnostics**; P10-02/05/06/08/09/10, P11-02/03/04/05 | **B** | Version×metric, method×regime, LONG/SHORT/session/liquidity/exchange/window; causal transition OOS và covariance aligned/signed/PSD. Export manifest, drill-down blockers, cell coverage và provenance. | W06; W04 writer đã kết thúc. | Mọi cell truy về config/cohort/ledger; subtotal khớp; thiếu dữ liệu là insufficient/`null`. Transition không được trình bày như xác suất thắng. GET không optimizer/replay; dữ liệu chẩn đoán không bỏ risk caps. |
| **W08 — Code pilot và monitor, vẫn tắt**; P11-05/07/08/09 | **A** | Nối decision authorization với P8 allocation trong cùng transaction; consume decision idempotent; recheck scope/evidence/quote/risk trước commit. Persist halt; quản lý position đang mở và exit độc lập dừng entry. Covariance chỉ thêm gate nếu đã có bằng chứng. | W03/W07; B bàn giao router và C bàn giao scanner. | Race/double callback/retry/restart không entry thứ hai, không DCA; không tăng vốn/leverage. Rollback giữ ledger/trial/positions, exit quote hợp lệ. Unit/integration bằng fixtures; **chưa bật pilot thật**. |
| **W09 — Frontend/PWA**; P10-09, P11-10 | **B** | Hiển thị version/window/CI/stress/coverage/cost/risk/blockers; responsive, offline/reconnect, shell-only cache và khả năng cài đặt. | Backend contracts W07/W08 đã ổn định. | Browser kiểm thử thực; Windows và điện thoại đích có checklist/screenshot/log. Emulation không được gọi là đã thử thiết bị thật. Không đưa optimizer/training vào request hoặc client. |
| **W10 — Benchmark và deployment**; P8-O6, P11-10 | **C** | So sánh cùng feed/máy/cấu hình shadow off/on; đo signal→decision→fill, quote age, queue/DB waits, CPU/RAM và markout. Chạy Docker/Linux/systemd/volume/loopback/secrets checks trên môi trường phù hợp. | W05/W08; frontend fixes do B xử lý, C không sửa UI. | Khóa SLO từ baseline trước tối ưu và trước cửa sổ đánh giá cuối; báo số mẫu và overhead đo được. Docker build/start/stop/recovery, Linux x64/ARM CI thực; thiếu máy/thiết bị ghi pending. APK/EXE chỉ quyết định sau benchmark. |
| **W11 — QA và đóng băng code cuối**; checklist chung | `reviewer_qa` mới; coordinator khóa snapshot | Review actual diff; full Python/JS/CI; failure injection funding/stage/capture/pilot/cleanup; kiểm tra tính tái lập. Coordinator pin commit, effective configs, model/artifact/cost contract và DB nghiên cứu cho từng experiment. | W02–W10 trong phạm vi triển khai đã hoàn tất; không còn writer source. | Software gate đạt, migration/rollback proof, source không đổi trong replay. Các module funding/schema/ablation/pilot trọng yếu có fingerprint. Không ghi “CI đạt” từ Windows local tests. |
| **W12 — Research và chọn candidate**; P9-01…10, P10-01/07/10 | **B** thu dữ liệu; **QA** đánh giá độc lập | Trên engine cuối đã pin: smoke public capture 60 giây; sau đó cohort thực theo registration. Replay baseline/candidate và stress vào output mới; lưu toàn bộ candidate search và failed/blocked. | W11 và đủ provenance/coverage/maturity. | Sáu ledger độc lập; report/ledger tái lập; fees/funding/slippage/risk/equity và capital reuse đối chiếu. Candidate được khóa từ research; không chọn winner rồi thay ngân sách/ngưỡng. |
| **W13 — Holdout rồi forward**; P9-09, P11-06 | **B** vận hành capture; **QA** verify | Đăng ký mỗi stage trước window; giữ candidate/config/engine/cost/scope/thresholds; stage không overlap, có purge/embargo. Thu liên tục, chờ mature, gắn receipt từ recorder đáng tin và evaluate báo cáo bất biến. | W12; holdout đạt trước khi thực thi forward chính thức. | Registered-before-window, mature-after-end+horizon; sample/time/block floors và economic/risk/stress/coverage gates đồng thời đạt. Thiếu evidence giữ shadow/ABSTAIN; không mở holdout lại để chỉnh. |
| **W14 — Kích hoạt pilot paper giới hạn**; P11-07/08/09 | Coordinator vận hành; **A** hỗ trợ trên code đã pin | Chỉ bật scope method/regime/symbol/budget đã khóa của chính engine vượt W13; đo monitor thực, stop/rollback khi breach. | W13, P8 risk và SLO đạt; cùng engine/config deployment đã được kiểm chứng. | Pilot ledger riêng, không DCA, không reset trial/vốn; audit entries/exits/halt/restart. Nếu code/config tài chính đổi, dừng activation và enrollment lại; không chuyển chứng nhận cũ sang engine mới. |
| **W15 — Kiểm chứng cuối và bàn giao**; toàn roadmap | `reviewer_qa` mới, rồi `knowledge_curator` | QA đọc kết quả pilot/deployment/CI và kiểm chứng độc lập. Curator ghi đã làm/chưa làm, ADR, vận hành/rollback/module map. Coordinator tích hợp và Git trong quyền đã giao. | Gói thuộc scope đã hoàn thành và writers dừng. | Report có hashes, raw logs, limitations, pending rõ ràng; cập nhật tài liệu từ proof, không tự retrain model. Hai vòng repair không đạt thì Tech Lead/Architect tách gói hoặc đổi thiết kế. |

## 4. File scope để tránh hai writer cùng file

| Nhóm và cửa sổ sở hữu | File được phép sửa / tạo |
|---|---|
| **A — W03 tài chính** | `learning/economic_portfolio.py`, `learning/economic_evidence.py`, `learning/_portfolio_schema.py`, `learning/_portfolio_execution.py`, `learning/_portfolio_equity.py`, `learning/_live_matching.py`; các facade `learning/paper_portfolio.py`, `learning/paper_trade_tracker.py`, `learning/_portfolio_reporting.py` chỉ khi interface được Architect chốt; `learning/research_funding.py` và `tests/test_research_funding.py` **mới dự kiến**; các tests P9/evidence/P8/single-entry liên quan. |
| **B — W02/W04 dữ liệu** | `learning/experiment_matrix.py`, `learning/research_cohort.py`, `ops/research_capture.py`, `portfolio_research.py`; `data_collector.py`, `_collector_derivatives.py`, `_collector_models.py` khi cần raw funding/mark/lookback; tests capture/cohort/matrix/integration. `learning/research_contract.py` và test tương ứng **mới dự kiến** nếu cần tách schema. |
| **C — W05 vận hành** | `ops/p8_readiness.py`, `ops/local_system.py`, `ops/windows.ps1`, `scanner_core.py` trong cửa sổ W05; `ops/runtime_probe.py` và test readiness/probe **mới dự kiến**; tests health/cleanup. |
| **A — W06 strategy** | `learning/research_ablations.py`, `tests/test_research_ablations.py` **mới dự kiến**; `scalp_engine.py`, `learning/market_producers.py`, evaluator/evidence và tests liên quan. B kết thúc thay producer trước khi A nhận scope này. |
| **B — W07 matrix/router** | `learning/experiment_matrix.py`, `portfolio_research.py`, `learning/market_router.py` cho diagnostics/evidence; `app_dashboard/research_portfolio.py`, `app_dashboard/research.py`, `app_dashboard/web.py`; tests matrix/router/API. |
| **A — W08 pilot/monitor** | Sau handoff: `learning/market_router.py`, `scanner_core.py`, `config/router.py`, portfolio/schema/execution/lifecycle thuộc A; `ops/router_monitor.py` và tests monitor **mới dự kiến**; P11/P8/single-entry/integration regressions. |
| **B — W09 frontend** | `app_dashboard/static/research.html`, `app_dashboard/static/research.js`, `app_dashboard/static/research-sw.js`, các assets cần thiết; `tests/test_research_ui.js` và tests projection/API được giao. Không sửa backend router đã bàn giao A. |
| **C — W10 benchmark/deployment** | `ops/research_benchmark.py`, tests benchmark **mới dự kiến**; `.dockerignore`, `deploy/docker/*`, `deploy/training/*`, tests cấu hình deployment nếu cần. Không sửa source allocation/router/UI thuộc A/B. |
| **QA — mọi pha** | Chỉ `.setup/<run>/review/` cho logs/XML/fixtures/DB tạm; findings gửi đúng owner, không tự sửa application. |
| **Curator — W15** | `p8-p11-implementation.md`, `p8-p11-agent-plan.md`, `docs/P9_P11_RESEARCH.md`, `docs/WINDOWS_SETUP.md`, `docs/VPS_TRAINING_GUIDE.md`, ADR mới trong `docs/`; `.agents/memory/module-map.md`, `.agents/memory/tech-decisions.md` chỉ với scope project knowledge được coordinator giao sau QA. |

`research_cohort.py` luôn do **B** sở hữu: A bàn giao schema và phương trình đối
chiếu funding; B cập nhật audit và fingerprint. Fingerprint phải bao gồm các
module mới quyết định tiền/strategy/pilot/schema, không chỉ module cũ. Các tests
integration hoặc P9 dùng chung cũng phải handoff theo pha; không hai Engineer
cùng sửa một test file. Mở rộng scope cần coordinator cập nhật assignment trước.

Trong W03, **W03a** là event/schema settlement và calculator thuần đã có fixtures
đối chiếu tay; **W03b** là hạch toán vào ledger/equity và đối chiếu vốn. A bàn giao
interface W03a cho B trước khi B tích hợp thu funding ở W04. Những phần cadence,
stage contract và reconnect độc lập có thể được B chuẩn bị trước bàn giao này.
Replay/gate tests đọc fingerprint toàn engine chạy khi writers đã dừng hoặc
trên checkout riêng đã pin; không chạy trên source đang được agent khác sửa.

## 5. Thứ tự đợt chạy và điều kiện chuyển pha

| Đợt | Thread/công việc | Điều kiện chuyển tiếp |
|---|---|---|
| 1 | Tech Lead chốt scope; Architect W01 và Reviewer baseline chỉ đọc. | Có interfaces, failure matrix và phân công rõ. |
| 2 | Tối đa ba Engineer: A W03; B W02 rồi W04; C W05. B tích hợp funding sau W03a. | Gói đơn vị đạt; coordinator dừng writers rồi tích hợp/replay. |
| 3 | A W06; sau đó B W07. QA có thể thu cohort/replay sơ bộ trên checkout riêng đã pin. | Ablation từ raw data, matrix và đối chiếu ledger đạt; proof sơ bộ không cấp quyền cho engine còn thay đổi. |
| 4a | A W08. B/C chỉ chuẩn bị phần UI/deployment độc lập trên contracts đã khóa, chưa chạy nghiệm thu tích hợp. | A bàn giao backend pilot/monitor đã kiểm thử, vẫn disabled. |
| 4b | B tích hợp/kiểm tra W09; C chạy W10 benchmark và deployment trên engine W08 đã bàn giao. | API integration, benchmark/SLO và platform proof có trạng thái rõ; các file không trùng ownership. |
| 5 | QA mới W11; coordinator khóa commit/config và checkout experiment bất biến. | Không còn source writer, các gate phần mềm/data cần thiết đạt. |
| 6 | B W12 research→W13 holdout→forward; QA đánh giá mỗi stage. | Outcomes mature và gate đủ bằng chứng; thời gian chờ không được thay bằng coding/test fixtures. |
| 7 | Coordinator/A W14 paper pilot, rồi QA mới và Curator W15. | Risk/ledger/latency/rollback proof; bàn giao đã làm và còn pending. |

**Pilot/monitor phải được viết và kiểm thử trước lần freeze cuối; kích hoạt
pilot là bước khác, sau holdout/forward.** Worktree cố định giữ khả năng tái lập
của engine cũ; nó không làm evidence engine cũ hợp lệ cho deployment mới.
Nếu sửa engine hoặc config tài chính sau enrollment, giữ artifact cũ để audit
và đăng ký/thu bằng chứng mới. Không chỉnh hash để vượt binding.

Đợt đầu thực thi nên giao rõ ba đầu việc: B sửa W02; A làm W03a settlement
adapter/schema; C lấy W05 startup/backup/runtime receipt. B mới thu stage chính
thức khi W04 hoàn chỉnh và engine cuối đã khóa.

## 6. Các gate nghiệm thu bắt buộc

| Gate | Điều kiện |
|---|---|
| **Phần mềm** | Regression single-entry/no-DCA, P8 caps, migration/restart, duplicate/transaction và cleanup đạt; required CI có kết quả thực. |
| **Dữ liệu** | Nguồn/raw/contract/manifest/clock/cadence/funding/rules/mark và receipt đủ; rejected/missing/pending vẫn được tính trong coverage. |
| **Kinh tế** | Funded ledger authoritative; CI một phía với alpha tối đa 0,05 được hiệu chỉnh finite trial budget; lower bound cải thiện vượt mức tối thiểu dương đã khóa và lower bound utility candidate dương; stress/risk/data gates cùng đạt. Đơn vị utility và bootstrap phải được khóa nhất quán. |
| **Ngoài mẫu** | Research/holdout/forward tách cửa sổ và outcome horizon; candidate và thresholds bất biến; trusted capture, registered-before-window và mature-after-end+horizon. |
| **Vận hành paper** | Cùng engine/config được kiểm chứng; scope/budget nhỏ; đầy đủ P8 gates; latency đạt SLO đã khóa; halt và exit/restart hoạt động, ledger được giữ. |

Evaluator hiện có floors **200 closed positions mỗi nhánh, 30 ngày quan sát,
30 blocks có settlement**. Đây là điều kiện tối thiểu, không chứng nhận edge.
Block length/draws/seed, correction, tail resolution, horizon và tính phù hợp
của bootstrap phải được chốt trước holdout. Brier/ECE báo riêng, không bù gate
tiền/risk thất bại. Không hứa ngày hoàn tất gate: phụ thuộc fills, regime coverage,
maturity và độ bất định. Không có đủ mẫu thì kết luận hợp lệ là pending/blocked.

Funding dùng exposure tại thời điểm settlement; vốn khả dụng chỉ thay đổi khi
cashflow được nhận/hạch toán theo arrival chronology. Không sửa ngược allocation
quá khứ khi nhận funding muộn. Không dùng entry notional thay settlement mark
mà vẫn gọi là actual. Thiếu nguồn/rate/mark/contract size/coverage phải hiện rõ.

Schema funding nên thêm bảng cashflow có idempotency key theo account/position/
contract/settlement. Giữ UNIQUE hiện có của event ledger; nó không biểu diễn
nhiều funding payments cho một position. Rollback dùng code hiểu schema mới với
router disabled; không quay về code cũ không hiểu tiền đã hạch toán, không reset
ledger/trials. Restore snapshot chỉ làm trên môi trường nghiên cứu cô lập.

## 7. Lệnh kiểm tra và bộ artifact bàn giao

Targeted tests chạy sau sửa tương ứng; tên test file “mới dự kiến” chỉ chạy sau
khi Engineer tạo. Các lệnh sau đã có trong repository:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_experiment_matrix.py tests/test_economic_evidence.py -q
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_p9_portfolio_replay.py tests/test_p8_sizing_correctness.py tests/test_single_entry_execution.py -q
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_research_capture.py tests/test_research_cohort.py tests/test_research_integration.py -q
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_p11_market_router.py tests/test_execution_db_contention.py tests/test_runtime_cleanup.py -q
```

Tại điểm nghiệm thu sau khi writers dừng:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/ -q
node --check app_dashboard/static/research.js
node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js tests/test_research_ui.js
.\.venv\Scripts\python.exe .agents/scripts/check_codex_agents.py
.\.venv\Scripts\python.exe -m unittest discover -s .agents/scripts/tests -v
.\.venv\Scripts\python.exe .agents/scripts/generate_manifest.py --check
.\.venv\Scripts\python.exe .agents/scripts/dependency_graph.py --check
.\.venv\Scripts\python.exe .agents/scripts/validate_kit.py
```

Nếu chỉnh managed `.agents/` project knowledge/toolkit: coordinator chạy
`dependency_graph.py`, `generate_manifest.py`, rồi hai lệnh `--check` và
`validate_kit.py` sau integration cuối. Required CI hiện gồm Ubuntu Python
3.10/3.13, Windows Python 3.13 và Linux deployment x64/ARM. CI sửa bởi coordinator
nếu cần; không quy test Linux bỏ qua trên Windows thành Linux đã đạt.

Mỗi gói bàn giao: commit/engine/config/cost/cohort hashes, registration/scope,
raw log/XML, ledger/reconciliation hoặc runtime receipt, counts/coverage/gaps,
findings đã sửa và pending, lệnh chạy lại và rollback. Artifacts riêng tại
`.setup/<run>/`; không dùng credentials hoặc database production. Training,
bootstrap, orchestration và hash verification ở ngoài quote/order processing.

Kế hoạch này giữ **single-entry, không DCA, sizing/risk caps và bảo toàn vốn**.
Live exchange execution nằm ngoài scope. Lượt này chỉ hoàn thành kế hoạch;
implementation, activation và publication tiếp theo là các bước riêng theo task
được giao, không được ghi là đã làm từ bảng kế hoạch.

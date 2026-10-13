# Triển khai checklist P8–P11

Nguồn: `D:\CryptoScanner_P8_P11_Checklist.md`, đối chiếu 13/10/2026 (Việt Nam).
Mục tiêu: kiểm chứng P8, xây replay hai danh mục và các gate P9, ma trận P10,
router P11; kiểm thử từng bước trên dữ liệu tách khỏi DB vận hành.

- [ ] P8-O1–O6: xác minh version/config/trial, backup và phục hồi thử; LONG/SHORT,
  audit allocation và baseline runtime (thiếu quan sát phải là `null`).
- [ ] P9-01–03: audit coverage/provenance, khóa cohort/config/chi phí và sửa metadata replay.
- [ ] P9-04–06: replay arrival-order vào hai DB/ledger độc lập bằng risk/matching P8;
  đối chiếu equity, phí, drawdown và vốn tái sử dụng với ledger.
- [ ] P9-07–10: block bootstrap ghép cặp, stress 6/12 bps và gate kinh tế riêng;
  khóa holdout/forward và báo cáo bất biến qua CLI/API.
- [ ] P10-01–04: registry giữ cả failed/blocked, ma trận phiên bản, ablation và tương tác;
  dùng kết quả P9, giữ config và cohort hashes.
- [ ] P10-05–10: method×regime, phân nhóm, kiểm soát thử nhiều lần và covariance PSD;
  export/dashboard chỉ đọc báo cáo đã lưu.
- [ ] P11-01–06: producers độc lập gồm cơ hội range, regime causal/transition,
  telemetry TTL và router shadow có abstain; capture trước outcome.
- [ ] P11-07–10: pilot paper khóa scope/budget sau khi gate prospective đạt,
  monitor/rollback giữ position/ledger, đo latency và PWA/offline.
- [ ] Nghiệm thu: regression Python/JS, replay/backtest thực, báo cáo overhead và
  hướng dẫn vận hành/rollback; phân biệt code đã kiểm chứng với bằng chứng còn chờ.

Không mở live exchange trading. Holdout, paper forward và pilot chỉ được ghi
đạt khi dữ liệu prospective thật đã mature và các gate khóa trước đồng thời đạt.
Kết quả chạy tại `.setup/p8-p11/`; code và tài liệu được giữ trong workspace để review.

## Checkpoint research/shadow ngày 13/10/2026

Đây là bản cập nhật tiếp nối theo checklist, chuẩn bị đưa code đã kiểm chứng lên
GitHub. Các ô ở trên là nghiệm thu toàn bộ roadmap; vẫn để mở khi còn thiếu
dữ liệu vận hành, bằng chứng kinh tế hoặc tích hợp thực tế. Hướng dẫn CLI và
giới hạn hiện tại ở [P9_P11_RESEARCH.md](docs/P9_P11_RESEARCH.md).

| Phần | Đã triển khai và kiểm chứng phần mềm | Chưa nghiệm thu |
|---|---|---|
| P8 | Audit chỉ đọc, cấu hình thực, archive/restore 52 bảng và checksum 24 file; regression sizing/risk LONG/SHORT. | Audit chưa quan sát runtime đang chạy; latency execution không có mẫu, giữ `null`. Chưa có cohort SCALP trưởng thành. |
| P9 | Cohort khóa arrival-order/config/engine; hai ledger độc lập dùng allocator/matcher P8, thêm 6/12 bps stress, latency/depth; gate bootstrap ghép cặp và đối chiếu ledger. | Funding settlement thực chưa đi vào funded ledger; cohort thị trường thực, backtest đủ coverage và bằng chứng ngoài mẫu chưa có. |
| P10 | Registry bất biến giữ cả blocked/failed; ngân sách thử nghiệm, khóa holdout/forward; ma trận phiên bản, interaction và covariance causal/PSD diagnostics; CLI/API/dashboard chỉ đọc kết quả đã lưu. | Chưa chạy các ablation/cohort thực, holdout và forward trưởng thành. Diagnostics không tự thay thế risk gates. |
| P11 | Producers độc lập LONG/SHORT, causal regime/transition và TTL; router SELECT/ABSTAIN, capture bất biến; scanner nối shadow qua worker nền, chờ writer hoàn tất khi đóng. | Chưa bật pilot; chưa nối pilot vào allocator; chưa có forward đủ gate và phép đo overhead/SLO thực. |

Giữ single-entry, không DCA, vốn và risk caps P8. Kiểm tra engine/config/chi
phí của evidence được chuẩn bị ngoài đường xử lý quote. Router mặc định tắt,
mode `shadow`; code research không tự quảng bá chiến lược hay bật live trading.

Kiểm chứng độc lập tại `.setup/company-20261013/push-review/`: **101 passed**
cho capture/router/evidence/registry/integration, **84 passed** cho replay và
risk/single-entry, **26 passed** cho sửa shutdown/config/cleanup. JavaScript:
**15 passed**; toolkit: **26 passed**, validators không có lỗi/cảnh báo. Các
nhóm có thể trùng bài, không cộng thành tổng suite. Full suite cuối checkpoint
trên Windows/Python 3.13 đạt **1049 passed, 9 skipped, 74 subtests passed**;
9 bài bỏ qua yêu cầu Linux. XML và log tại
`.setup/company-20261013/push/final-tests.xml` và `final-tests.log`.

Audit `.setup/company-20261013/p8-audit-cli-fixed.json` xác minh backup nhưng
`operational_evidence_complete=false`: chưa quan sát runtime và thiếu latency.
Replay tổng hợp trước đó có **661 events, 31 daily blocks, 210 baseline fills,
180 candidate fills**, sáu ledger; bị chặn bởi `synthetic_source`,
`runtime_funding_is_context_estimate` và `engine_changed_during_replay`. Không
dùng artifact engine cũ làm bằng chứng cho bản code hiện tại.

Đã sử dụng các thread role native theo `$crypto-company` để lập phạm vi, thiết
kế, sửa lỗi, kiểm chứng độc lập và cập nhật tài liệu. Các template Docker/VPS
chỉ được review cấu hình; chưa build container, chạy Linux/systemd hay deploy.
Phiên checkpoint này chưa chạy public capture thực, backtest trên cohort mới,
forward trưởng thành, pilot hoặc kiểm tra PWA trên thiết bị. Ghi nhận bài học
không đồng nghĩa huấn luyện lại model hay chứng minh lợi nhuận.

## Snapshot trước checkpoint research/shadow

Phần dưới ghi lại bản chốt trước đó trong ngày 13/10/2026. Các mô tả như
“chưa có gate kinh tế” và “chưa nối producers vào scanner” chỉ áp dụng cho
snapshot này; trạng thái hiện tại nằm ở phần checkpoint phía trên.

Theo yêu cầu mới, phiên này chỉ chốt và push các thay đổi hiện có; các mục lớn
ở trên vẫn chưa được đánh dấu hoàn tất.

- Đã ổn định launcher Windows, cleanup worker, xử lý SQLite bận và truy vấn
  funding có giới hạn; hướng dẫn tại [WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md).
- Đã kiểm chứng archive và phục hồi bản sao database: integrity đạt, số hàng
  của 52 bảng khớp; 24 file cấu hình/model/dependency có checksum backup khớp.
  Backup và receipt ở `.setup/p8-p11/`, chỉ lưu trên máy.
- P8: 16 kiểm thử LONG/SHORT, sizing và circuit breaker đạt. Audit chỉ đọc trên
  bản sao database có 672 setup WAVE, chưa có cohort SCALP trưởng thành;
  không suy ra hiệu quả SCALP từ dữ liệu WAVE này.
- P9: thêm `learning/research_cohort.py` để audit snapshot và khóa input arrival-order
  bằng hashes. `as_of_ms` của audit là nhãn snapshot, không lọc lịch sử theo thời gian;
  cutoff của cohort được kiểm tra riêng. `learning/economic_portfolio.py` replay
  hai ledger độc lập, cùng allocator/matcher P8, có stress thêm 6/12 bps và
  bảo toàn metadata replay. Đây là nền tảng nghiên cứu, chưa có gate kinh tế.
- P11: thêm cấu hình mặc định tắt và producers quan sát độc lập cho ba phương pháp,
  cả LONG/SHORT, có kiểm tra nến đóng và TTL flow. Chưa nối producers vào scanner.

Kiểm thử nền trước các module mới: **917 passed, 9 skipped, 74 subtests passed**;
9 bài bỏ qua yêu cầu Linux. JavaScript: **14 passed**. Kiểm thử các module mới:
**29 passed** (12 cohort/audit, 9 replay danh mục, 8 producer/config) trên database
tạm; XML/log nằm trong `.setup/`, không đưa lên Git. Các regression liên quan đến
replay, tape, sizing P8 và scalp runtime cũng đã đạt sau thay đổi metadata replay.

Phần còn lại: hoàn thiện audit vận hành P8; funding settlement thực tế cho P9
(replay hiện giữ cách ước tính funding của runtime), cohort quan sát thực và
backtest đầy đủ; bootstrap/CI và các gate kinh tế; registry/ma trận/covariance P10;
router/capture/transition/pilot/rollback P11 và tích hợp CLI/API/dashboard.
Replay giữ nguyên margin sau partial TP đến khi position kết thúc, theo runtime.
Fixture tổng hợp chỉ kiểm thử tính đúng của code, không chứng minh lợi nhuận.
Chưa có forward prospective trưởng thành, chưa bật pilot hay live trading.

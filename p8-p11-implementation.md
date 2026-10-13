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

## Bản chốt tiến độ ngày 13/10/2026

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

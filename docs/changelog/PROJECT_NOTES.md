# Ghi chú phát hành từ README v4

[Alpha.36 · Vùng WAVE và cấp vốn SCALP](../ALPHA_36.md) bổ sung giới hạn độ rộng, tùy chọn chỉ dời mốc chốt, kiểm tra quy tắc sàn và ma trận 2×2 cho cấu hình chốt một phần.

[Alpha.35 · Giá vào và chốt lời](../ALPHA_35.md) bổ sung so sánh theo thời điểm tín hiệu, làm mới nến SCALP và thử chốt một phần theo chi phí WAVE.

[Alpha.34 · Đối soát paper và so sánh cơ hội trước cổng](../ALPHA_34.md) bổ sung ma trận 2×2, tách SCALP theo báo giá và yêu cầu mã khóa trước khi mở tập kiểm tra WAVE có dữ liệu.

[Tối ưu điểm vào, SL và TP cho WAVE (P6–P11)](../WAVE_OPTIMIZER.md) chạy ngoại tuyến bằng `python -m learning.trade_optimizer data/learning.db --detail`. Kết quả thử nghiệm không tự thay đổi chiến lược đang chạy.

[Kiểm định WAVE trên giao dịch giấy](../WAVE_PAIRED_VALIDATION.md) dùng lệnh `python -m learning.wave_lab data/learning.db --walk` để so các phương án trên cùng tín hiệu và sổ mô phỏng 100 USDT.

[Kiểm định paper P0–P7](../PAPER_RESEARCH_P0_P7.md) hướng dẫn thu tín hiệu RSI, phát lại hai sổ, huấn luyện ngoại tuyến và đánh giá PnL sau chi phí vận hành.

Bản cập nhật single-entry: đã bỏ DCA, thêm chế độ `SCALP_ONLY`, khớp paper bằng
bid/ask và đo độ trễ. Xem [cấu hình, replay và kế hoạch kiểm chứng](../SINGLE_ENTRY_SCALP.md).

**Alpha.32 — thống nhất sizing và sửa cờ FVG/VWAP.**
Chi tiết P8 và phần còn lại: [Sizing correctness](../P8_SIZING_CORRECTNESS.md).
Chi tiết P7: [Research PWA](../P7_RESEARCH_PWA.md).
Chi tiết P6: [Adaptive governance](../P6_ADAPTIVE_GOVERNANCE.md).
Chi tiết P5: [Scalp research](../P5_SCALP_RESEARCH.md).
Chi tiết và checklist đã làm/chưa làm: [P4 data integrity](../P4_DATA_INTEGRITY.md). Các mốc trước: [P3 performance](../P3_PERFORMANCE.md), [P2 risk/execution](../P2_RISK_EXECUTION.md).
Chi tiết, cấu hình và phần còn lại: [P1 correctness](../P1_CORRECTNESS.md).
Hướng dẫn bật worker: [DERIVATIVE_OBSERVER](../DERIVATIVE_OBSERVER.md).
Hướng dẫn kiểm tra bản nâng cấp: [MARKET_MEMORY](../MARKET_MEMORY.md).
Triển khai Ubuntu x64/ARM64: [LINUX_DEPLOYMENT](../LINUX_DEPLOYMENT.md).
Bộ cài không tự bật scanner; cần chuyển dữ liệu và cấu hình trước khi start.
Changelog: [Alpha.22](../changelog/CHANGELOG_V4_ALPHA22.md).
`VERSION.txt` là nguồn phiên bản duy nhất; `APP_VERSION` đọc file này khi ứng dụng
khởi động. `python learning_cli.py --version` in đúng một dòng giống `VERSION.txt`.
Khi bump release, chỉ sửa `VERSION.txt` và cập nhật changelog tương ứng; giữ file
này cạnh `app_version.py` khi đóng gói/copy source. Xem
[changelog Phase 1](../changelog/CHANGELOG_V4_ALPHA21.md). PR confluence cần đối chiếu
phân bố grade trên `bars` thực tế trước merge; ngưỡng vẫn là 0.65/0.58.
Scanner health chạy độc lập trong `main.py`; xem [review bản push mới](../reviews/2026-09-19-upstream-review.md).
Bật push bằng `NTFY_ENABLED=true` và topic đã cấu hình. Health mặc định cảnh báo sau
3 chu kỳ lỗi, 5 phút rate-limit kéo dài, 10 phút report chưa gửi được; heartbeat mỗi giờ.
Các ngưỡng `SCANNER_HEALTH_*` nằm trong `.env.example`. Health trong process không
thay thế watchdog bên ngoài khi process chết; giữ PAPER/READ-ONLY.

Lab phiên giao dịch nằm tại `learning/labs/session_breakout.py`. Dùng duy nhất `.env.example` (đã hợp nhất `env.example`).
Cấu hình lab/regime được lưu trước khi mở holdout; đổi `.env` không mở lại kết quả đã chốt.
Selection cũ chưa hoàn tất nhưng thiếu snapshot sẽ báo `blocked_missing_config_snapshot`;
không xóa bản ghi để thử lại trên cùng holdout. Chi tiết tại
[changelog Phase 2](../changelog/CHANGELOG_V4_ALPHA21_PHASE2.md) và
[đánh giá cắt gọn](../reviews/2026-09-19-simplification.md).

Xem nhanh 10 trạng thái bằng `python learning_cli.py overview`; thêm `--json`
để lấy các dòng có cấu trúc. Các lệnh status cũ và JSON của `status` giữ nguyên.
Overview gọi lại các hàm status/cache, không chạy research, bootstrap, training,
repair hoặc promotion. Macro dùng báo cáo đã lưu (như `macro-correlation-status --latest`).
Constructor hiện có vẫn có thể khởi tạo bảng SQLite còn thiếu; đây không phải
kết nối DB read-only cưỡng chế. Thời gian hiển thị UTC, không có timestamp thì `-`;
`reported` chỉ xác nhận đọc được dữ liệu, không xác nhận scanner khỏe hay lab đạt gate.
Trạng thái được giữ theo nguồn; không tự gắn `stale` bằng một ngưỡng tuổi mới.
Dòng `status` tóm tắt dataset qua `LearningStore.status()`; lỗi ở một dòng hiện
`error` và loại exception, các dòng khác vẫn tiếp tục. Lệnh trả exit code 0 khi
bảng được tạo, kể cả có dòng lỗi: script giám sát cần kiểm tra `rows[].status`.

Mục 3.1a tách trình tự gate/validation/publication và chuyển policy sang kernel.
Mục 3.1b chuyển model sang cùng kernel cho state/audit và rollback, sau khi CI
policy xanh. Giữ transaction và gate cũ; model không đạt gate vẫn trả
`promotion_blocked`. Hai migration nằm trong hai PR riêng. Xem
[changelog Phase 3](../changelog/CHANGELOG_V4_ALPHA21_PHASE3.md) và
[đối chiếu hai luồng governance](../reviews/2026-09-20-governance-kernel.md).

Mục 3.2 chia định nghĩa cấu hình thành `config/base.py`, `config/labs.py` và
`config/governance.py`. `config/__init__.py` nạp môi trường, re-export toàn bộ
tên cũ, tạo 38 singleton và validate theo thứ tự cũ. Mọi `from config import X`
vẫn dùng như trước; không cần sửa caller hay `.env`.

Các chức năng quan sát thị trường của Alpha.20 tiếp tục hoạt động:
Panel nến live dùng DataCollector, có overlay entry/SL/TP và so sánh hệ thống với BTC.
Macro correlation đo vàng/WTI/DXY ở chế độ shadow; ORB/Fibonacci được kiểm chứng
offline với research/holdout riêng, không thay đổi tín hiệu hay entry production.
Xem [hướng dẫn Alpha.20](../changelog/CHANGELOG_V4_ALPHA20.md), gồm giới hạn nguồn macro,
ý nghĩa benchmark và các lệnh chạy lab. Giá mark/PnL và quản lý model
[Alpha.19](../changelog/CHANGELOG_V4_ALPHA19.md) tiếp tục hoạt động.
Phục hồi nến/lệnh và thử nghiệm ablation Alpha.18 vẫn có trong
[hướng dẫn Alpha.18](../changelog/CHANGELOG_V4_ALPHA18.md).

# Mục lục Crypto Scanner

[Chạy nhanh](../README.md) · [Bản đồ mã nguồn](ARCHITECTURE.md) · [Dữ liệu lưu ở đâu](DATA_LAYOUT.md) · [Đổi import Python](IMPORTS.md)

[Lộ trình Alpha.37–40](ALPHA_37_40_PLAN.md) · [Kiểm tra Alpha.37A](ALPHA_37A.md) · [Đo lường Alpha.37B](ALPHA_37B.md) · [Thử nghiệm Alpha.38–40](ALPHA_38_40.md) · [Bảng tiến độ PAPER](ALPHA_37_40_TRACKER.html)

[Kế hoạch PAPER Alpha.41–46](ALPHA_41_46_PLAN.md) · [Dữ liệu và sao lưu Alpha.41](ALPHA_41.md) · [Hướng giá Alpha.42](ALPHA_42.md) · [Khớp và quyết toán Alpha.43](ALPHA_43.md)

[Alpha.44A · A/A và tải](ALPHA_44A.md) · [44B · Ghép cơ hội](ALPHA_44B.md) · [44C · Cạnh tranh vốn và stress](ALPHA_44C.md) · [44D · Vận hành G0](ALPHA_44D.md) · [44E · Kiểm tra trước G0](ALPHA_44E.md)

## Bắt đầu và vận hành

- [Cài đặt, chạy scanner và nhận thông báo](guides/START.md)
- [Cách hình thành tín hiệu LONG và SHORT](guides/SIGNALS.md)
- [Thu thập dữ liệu, huấn luyện và kiểm định](guides/LEARNING.md)
- [Windows](WINDOWS_SETUP.md) · [Ubuntu](LINUX_DEPLOYMENT.md) · [Huấn luyện trên VPS](VPS_TRAINING_GUIDE.md)

## Từ tín hiệu đến kết quả

| Câu hỏi | Tài liệu |
| --- | --- |
| Điều kiện vào lệnh và khớp mô phỏng là gì? | [Một lần vào lệnh](SINGLE_ENTRY_SCALP.md) · [Thời điểm ghi nhận](SCALP_CLOCKS.md) · [Khớp lệnh](PAPER_FILLS.md) |
| Tại sao lệnh bị từ chối hoặc giảm khối lượng? | [Điều kiện cấp vốn](CAPITAL_ELIGIBILITY.md) · [Mức vốn](CAPITAL_LEVELS.md) · [Giới hạn danh mục](PORTFOLIO_GATE.md) |
| Rủi ro và chi phí được tính thế nào? | [Phơi nhiễm](RISK_EXPOSURE.md) · [Kịch bản bất lợi](STRESS_LOSS_GATE.md) · [Sổ cái](ACCOUNT_LEDGER.md) |
| Đánh giá sau khi khớp bằng cách nào? | [Chất lượng khớp](EXECUTION_QUALITY.md) · [Giá sau khi khớp](EXECUTION_MARKOUTS.md) · [Thoát từng phần](PARTIAL_EXITS.md) |
| So sánh điểm vào, SL và TP ở đâu? | [WAVE trên cùng tập tín hiệu](WAVE_PAIRED_VALIDATION.md) · [Bộ tối ưu WAVE](WAVE_OPTIMIZER.md) |
| Vì sao lệnh thắng nhận ít hơn R:R kế hoạch? | [R:R ròng tối thiểu](RR_GUARD.md) |
| Vùng WAVE quá hẹp hoặc SCALP không được cấp vốn? | [Kiểm tra và cấu hình Alpha.36](ALPHA_36.md) |
| Vì sao ít lệnh và payoff thay đổi? | [So hai giai đoạn, thử entry và TP Alpha.35](ALPHA_35.md) |
| Kiểm tra cơ hội trước cổng, đối soát tiền và khóa tập kiểm tra thế nào? | [Alpha.34](ALPHA_34.md) |
| Nên tập trung vào coin và điều kiện nào? | [Phân loại mục tiêu](TARGET_FOCUS.md) |

## Nghiên cứu và kiểm định

- Các nguồn đặc trưng gồm [dữ liệu phái sinh](DERIVATIVE_OBSERVER.md), [lịch sử thị trường](MARKET_MEMORY.md) và [Kronos](KRONOS_FEATURES.md).
- Đánh giá chiến lược qua [nghiên cứu xu hướng](TREND_RESEARCH.md), [xác suất](PROBABILITY_EVALUATION.md), [chất lượng phát lại](REPLAY_ACCEPTANCE.md) và [vòng đời thử nghiệm](LAB_LIFECYCLE.md).
- Đối chiếu [cơ hội đã ghi nhận](OPPORTUNITY_ACCOUNTING.md), [xếp hạng cơ hội](OPPORTUNITY_RANKING.md) và [hiệu quả sử dụng vốn](CAPITAL_EFFICIENCY.md).
- Theo dõi [nghiên cứu P0–P7](PAPER_RESEARCH_P0_P7.md), [quy trình R8](R8_PAPER_PIPELINE.md), [nhóm đối chứng](PAPER_08_SHADOW_COHORTS.md) và [điều kiện khớp tối thiểu](PAPER_10_EXECUTION_FLOOR.md).

## Các đợt nâng cấp

- [P1 tính đúng đắn](P1_CORRECTNESS.md) · [P2 rủi ro và khớp lệnh](P2_RISK_EXECUTION.md) · [P3 hiệu năng](P3_PERFORMANCE.md) · [P4 toàn vẹn dữ liệu](P4_DATA_INTEGRITY.md)
- [P5 scalp](P5_SCALP_RESEARCH.md) · [P6 quản lý mô hình](P6_ADAPTIVE_GOVERNANCE.md) · [P7 ứng dụng nghiên cứu](P7_RESEARCH_PWA.md) · [P8 khối lượng lệnh](P8_SIZING_CORRECTNESS.md)
- [Nghiên cứu P9–P11](P9_P11_RESEARCH.md) · [Nhật ký triển khai P8–P11](p8-p11-implementation.md)

## Bảo trì

- [Dữ liệu lưu ở đâu](DATA_LAYOUT.md) · [Bảng SQLite](SQLITE_TABLES.md) · [Công cụ trong scripts](IMPORTS.md#script-công-cụ)
- [Hướng dẫn tác nhân phát triển](CODEX_AGENTS.md) · [Bộ công cụ dự án](AGENT_SKILLS.md)
- [Lịch sử phiên bản](changelog/README.md) · [Đánh giá mã](reviews/) · [Kiểm toán](audits/) · [Số đo hiệu năng](benchmarks/)

Các bản đánh giá và nhật ký cũ lưu tên tệp tại thời điểm viết. Khi tra mã hiện hành, dùng [bảng đổi import](IMPORTS.md).

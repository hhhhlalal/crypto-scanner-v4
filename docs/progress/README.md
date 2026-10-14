# Tiến độ thực thi P8–P11

Ngày bắt đầu: 14/10/2026 (Asia/Saigon). Baseline: `9f71b1d`.
Kế hoạch: [p8-p11-agent-plan.md](../../p8-p11-agent-plan.md).

Mỗi task được nghiệm thu sẽ có một file riêng tại thư mục này, ghi phạm vi,
file thay đổi, lệnh kiểm tra, kết quả, bằng chứng và phần còn chờ.
Task có code nhưng chưa qua QA được ghi **đang kiểm chứng**, không ghi hoàn tất.
Các task lớn có thể chia thành phần a/b với báo cáo riêng; hoàn tất một phần
không đồng nghĩa hoàn tất cả task.

| Task | Trạng thái | Báo cáo |
|---|---|---|
| W01 Thiết kế và baseline | Hoàn tất thiết kế | [W01](W01-design.md) |
| W02 Stage registry | Đang thực hiện | — |
| W03a Funding contract/schema/calculator | Đang thực hiện | — |
| W03b Funding vào ledger/equity | Chờ W03a | — |
| W04 Capture prospective | Chờ W02/W03a | — |
| W05a Runtime receipt software | Đang thực hiện | — |
| W05b P8 vận hành thực tế | Chờ W05a; cần đủ mẫu | — |
| W06 Ablation | Chờ dữ liệu và funding | — |
| W07 Matrix/diagnostics | Chờ W06 | — |
| W08 Pilot/monitor disabled | Chờ contracts/backend | — |
| W09 Frontend/PWA | Chờ W07/W08 | — |
| W10 Benchmark/deployment | Chờ W05/W08 | — |
| W11 QA và freeze | Chờ W02–W10 | — |
| W12 Research/candidate | Chờ W11 | — |
| W13 Holdout/forward | Chờ W12 và dữ liệu trưởng thành | — |
| W14 Pilot paper | Chờ W13 và tất cả gate | — |
| W15 QA/bàn giao toàn roadmap | Chờ các phần nghiệm thu | — |

Giữ single-entry, không DCA và risk caps. Tests dùng dữ liệu tạm; không dùng
credentials hoặc database production. Kết quả software tests không chứng minh
lợi nhuận. Không chuyển evidence của engine cũ sang engine vừa sửa.

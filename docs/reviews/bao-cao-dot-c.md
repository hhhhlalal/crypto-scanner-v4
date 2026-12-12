# Báo cáo đợt C · Chứng minh phương án cải thiện có giá trị

Người làm: Agent 1. Ngày 12/12/2026. Chỉ mô phỏng: không dùng khóa API, không gửi lệnh, chặn lệnh thật giữ nguyên.

## Phạm vi và SHA

- **SHA đầu:** `e65a7ee` (main trước #102). **SHA cuối:** `37181b6` (main sau #113), cộng #114 đang chờ.
- **PR đã merge:** #102 P1.1a fill-quality-v1, #103 P1.1b markout-v1, #104 P1.1c cost_attribution và kiểm định phát lại, #105 P1.2a opportunity-accounting-v1, #107 P1.2b opportunity-ranking-v1, #108 P1.2c probability-evaluation-v1, #109 P1.3a stress-loss-gate-v1, #113 P1.3b risk-exposure-v1.
- **PR chờ merge:** #114 P1.3c capital-levels-v1.
- **Schema và migration:** chỉ #109 đổi hành vi đường khớp (cổng mới trước khi cấp vốn, mặc định bật). Các phần còn lại là module đọc hoặc báo cáo. Không đổi bảng dữ liệu.
- **Phục hồi bản trước:** `PAPER_ACCOUNT_STRESS_LOSS_GATE=false` tắt cổng của #109. Các module khác chỉ đọc, bỏ file là xong. Chi tiết trong từng tài liệu: `docs/OPPORTUNITY_ACCOUNTING.md`, `docs/OPPORTUNITY_RANKING.md`, `docs/PROBABILITY_EVALUATION.md`, `docs/STRESS_LOSS_GATE.md`, `docs/RISK_EXPOSURE.md`, `docs/CAPITAL_LEVELS.md`.
- **Test:** `PYTHONUTF8=1 python -m pytest tests/ -q -p no:cacheprovider`. Lần chạy cuối trên nhánh #114: 1635 đạt. Không test cũ nào bị sửa để che sai lệch.

## Kết quả theo điều kiện đạt

**P1.1 · đạt trên fixture.** Phát lại cùng dữ liệu và cấu hình cho cùng sổ. Dữ liệu sau bước k không đổi quyết định trước bước k. Tăng phí và trượt giá trên cùng các lần khớp làm PnL từng lệnh thấp hơn, và phần chênh được tách thành giá khớp, chi phí ở cùng lượng, kích thước và lựa chọn. Một phát hiện để ngỏ: `net_r_after_fill` có thể tốt lên khi khớp tệ hơn ở lệnh lỗ do gap, vì mẫu số R đổi theo. Đã ghi trong tài liệu, chưa đổi công thức.

**P1.2 · đạt trên fixture.** Mỗi cơ hội có đúng một trạng thái cuối và lý do. Tiền từng nhánh khớp sổ. Chênh lệch hai nhánh được tách theo kích thước, chi phí, khớp và đường giá, lựa chọn, lệnh bị thay thế và phần chưa quyết toán. Khi dữ liệu chỉ có sau cắt top 5, báo cáo ghi phạm vi `top5_only`. Đánh giá xác suất có Brier, đường hiệu chuẩn theo nhóm, lãi ròng từng nhóm, mức đổi từ nghiên cứu sang forward, và ghi tác động bằng 0 khi mô hình không đổi quyết định.

**P1.3 · đạt trên fixture, còn hai việc.** Đã có:

- Cổng lỗ khi căng chặn lệnh mới nếu đóng ngay theo giá bảo thủ vượt lỗ ngày 3%, hoặc mọi SL cùng bị xuyên vượt drawdown 10%. Lệnh đang mở vẫn thoát được.
- Báo cáo rủi ro mở: theo chiều, tỷ lệ ký quỹ, tập trung, cùng chiều với BTC, khoảng cách thanh lý, lỗ đuôi.
- Dừng tiến trình giữa chừng rồi chạy lại trên cùng cơ sở dữ liệu cho cùng lệnh, vị thế, sự kiện, sổ tiền, số dư, đỉnh vốn và nhật ký cầu dao như chạy liên tục.
- Gửi lại cùng tín hiệu và báo giá không đổi sổ.
- Ba SL gap cùng lúc: sổ tiền vẫn khớp, không vượt giới hạn.
- So các mức vốn và kiểm tra từng chân của rổ chia đều theo rule hợp đồng (#114).

Đo độ trễ trên cùng tải (fixture 3 lệnh, 4 bước, 30 lần mỗi chế độ, máy CI cục bộ): tắt cổng trung vị 26,0 và 27,6 ms, bật cổng 28,2 và 27,4 ms mỗi lần chạy. Chênh lệch nằm trong nhiễu. Đây là tải tổng hợp, chưa phải tải thật.

## Chưa làm và lý do

- **P1.1:** chưa phát lại khớp một phần, tin đến muộn, mất kết nối và mất thanh khoản lúc thoát trên dữ liệu thật; chưa tách chi phí theo độ trễ; chưa dựng lại sổ từ luồng độ sâu; chưa có phí theo bậc tài khoản có bằng chứng; tuổi ladder hợp lệ chưa khóa từ dữ liệu. Tất cả cần luồng độ sâu đã thu, hiện chưa có. fapi.binance.com trả mã 451 từ môi trường này.
- **P1.3:** chưa có phép thử phí funding tăng đột biến trong danh mục; chưa có bậc ký quỹ duy trì theo từng mã (cần endpoint tài khoản) và nhãn ngành (chưa thu). Báo cáo rủi ro ghi rõ hai giới hạn này.
- **Rule hợp đồng lịch sử** không có trên data.binance.vision, nên phép kiểm rổ 20 mã cần người vận hành đưa rule đã thu kèm thời điểm.

## Bảng tổng hợp

Đợt C chỉ xây công cụ đo và kiểm thử trên fixture tổng hợp. Chưa chạy đối chứng và ứng viên trên dữ liệu thật, nên các ô dưới đây không có số. Không điền 0.

| Chỉ tiêu cùng giai đoạn và vốn | Đối chứng | Ứng viên | Chênh lệch và độ bất định |
|---|---|---|---|
| Số ngày quan sát, ngày quyết toán, vị thế đã đóng | Chưa chạy trên dữ liệu thật | Chưa chạy | Chưa có |
| PnL giá, phí, spread/trượt, funding, chi phí vận hành | Chưa chạy | Chưa chạy | Công cụ tách có ở #104, #105 |
| USDT ròng mỗi ngày và lũy kế, cận dưới sau điều chỉnh số lần thử | Chưa chạy | Chưa chạy | Chưa có |
| Lợi suất trên vốn, drawdown, CVaR, ngày xấu nhất, thời gian hồi phục | Chưa chạy | Chưa chạy | Chưa có |
| Quay vòng vốn, tiền khả dụng, lệnh từ chối, tỷ trọng 5 mã lớn nhất | Chưa chạy | Chưa chạy | Trạng thái cơ hội và lý do từ chối có ở #105 |
| Cộng 6/12 điểm cơ bản, trễ tăng, độ sâu giảm, kịch bản lỗi | Chưa chạy | Chưa chạy | Kịch bản lỗi có test ở #109, #113 |
| Quyết định, lý do, điều kiện xem xét lại, cách quay lui | Tiếp tục mô phỏng | Không có ứng viên nào được đề xuất | Xem lại khi có dữ liệu forward đủ ngày và luồng độ sâu |

**Quyết định:** giữ nguyên trạng thái nghiên cứu và giao dịch mô phỏng. Chưa có bằng chứng kinh tế mới để đổi quyết định trong kế hoạch.

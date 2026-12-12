# Phân chia công việc: kế hoạch nâng cấp crypto-scanner-v4

Ngày lập: 12/12/2026
Repo: hhhhlalal/crypto-scanner-v4
Kế hoạch gốc: `docs/reviews/crypto-scanner-v4-ke-hoach-nang-cap.md` (trên main)

File này nằm trong repo, tại `docs/reviews/phan-chia-cong-viec.md`. Hai agent đọc nó trên main và trao đổi với nhau qua mục "Ghi chú phối hợp" ở cuối file.

Hai người làm:
- **Agent 1 (Claude, đang làm):** đợt C, sau đó đợt D.
- **Agent 2 (agent mới):** dọn phần còn sót của đợt A và B.

Hai phần này tách được vì đợt C chủ yếu thêm mới (dữ liệu khớp lệnh, phát lại, chia vốn, rủi ro), còn phần sót của A và B sửa lõi sổ paper, funding và scanner.

## Trạng thái lúc lập file (20:00, 12/12/2026)

- Đợt A (P0.1 đến P0.4b) và đợt B (#86 đến #101) đã lên main.
- Đợt C, P1.1: #102 (chất lượng khớp lệnh) và #103 (biến động giá sau khớp) đã lên main. PR nháp #104 (kiểm tra phát lại, tách nguồn chênh lệch lãi lỗ) đang chờ CI.
- Đợt C, P1.2a (trạng thái cuối cho từng cơ hội, đối soát tiền từng nhánh với sổ, tách chênh lệch giữa hai nhánh): PR nháp #105 đang chờ CI.
- Chưa có số backtest trên dữ liệu thật cho các thay đổi đợt A đến C.

## Agent 1 (Claude) nhận

### Đợt C
1. **P1.1, hoàn tất:**
   - Đưa #102, #103 và PR thứ ba (phát lại không nhìn tương lai, chi phí đơn điệu, tách chênh lệch PnL) qua CI.
   - Phát lại tình huống xấu: khớp một phần, tin đến trễ, mất kết nối, giá nhảy, thiếu thanh khoản lúc thoát lệnh.
   - Tách chi phí theo độ trễ.
   - Dựng lại sổ lệnh từ luồng độ sâu, bậc phí tài khoản dựa trên bằng chứng.
   - Ngưỡng tuổi sổ lệnh "còn mới": cần ghi luồng độ sâu thật, làm khi có dữ liệu.
2. **P1.2:** hai tài khoản mô phỏng độc lập, chia vốn có giới hạn, đánh giá model ML. Chia làm ba PR:
   - P1.2a: mỗi cơ hội một trạng thái cuối và lý do, đối soát tiền từng nhánh với sổ sự kiện, tách chênh lệch giữa hai nhánh (lựa chọn, kích thước, chi phí, vốn bị chiếm, lệnh bị thay thế), giới hạn kết luận trong top 5.
   - P1.2b: so thứ tự hiện tại, quy tắc đơn giản và xếp hạng theo USDT tăng thêm, có tính thời gian chờ khi gom nhóm.
   - P1.2c: Brier, đường hiệu chuẩn, số mẫu và lợi nhuận ròng theo nhóm dự báo, mức suy giảm từ nghiên cứu sang forward.
3. **P1.3:** rủi ro và khôi phục.
4. **Báo cáo đợt C** theo mẫu mục 9 của kế hoạch.

### Đợt D và thí nghiệm A1 đến A5
Bắt đầu sau khi đợt A đến C đạt nghiệm thu, như kế hoạch yêu cầu. Agent 1 nhận, trừ khi Thái chia lại.

## Agent 2 nhận: phần còn sót của đợt A và B

1. **HYBRID không ghi tín hiệu scalp vào `paper_trades`:** #96 đã thêm lý do "không đăng ký" vào nhật ký quyết định, nhưng scanner vẫn không đăng ký tín hiệu. Cần sửa cách chạy và thêm test.
2. **Giá thanh lý cho hợp đồng bị hủy niêm yết** (P0.3).
3. **Lịch funding theo từng hợp đồng** (P0.4): bảng gồm ngày niêm yết, ngày hủy niêm yết, đổi chu kỳ funding, và trạng thái "dữ liệu mâu thuẫn".
4. **Phí sàn theo từng lần khớp** ghi riêng trong sổ sự kiện (P0.6).
5. **Đối soát paper với backtest theo từng kỳ** (P0.6).
6. **Tín hiệu cũ:** bước thu thập cho nghiên cứu đang bỏ tín hiệu cũ từ 300 giây trở lên (giờ đã ghi là "cũ"). Xem kế hoạch muốn giữ lại hay loại, rồi làm theo.

Đã xong, không cần làm lại: đánh dấu "chỉ để nghiên cứu" khi thiếu quy tắc hợp đồng hoặc độ sâu (#94); dashboard, đỉnh vốn và bộ ngắt đọc từ sổ sự kiện (#95).

## Quy tắc chung cho cả hai

- **Chỉ mô phỏng:** giữ nguyên chặn đặt lệnh thật, không dùng khóa API, không gửi lệnh.
- **Mỗi PR nhắm thẳng vào main,** tạo nhánh từ main mới nhất. Không xếp chồng PR của agent này lên PR của agent kia. Hôm nay đã có PR xếp chồng bị merge vào nhánh cũ thay vì main.
- **Để PR ở dạng nháp,** chờ CI xanh trên cả Linux và Windows rồi báo Thái. Không tự merge.
- **Trước khi mở PR,** cập nhật nhánh theo main để tránh xung đột. Các file dễ đụng nhau: `docs/PARTIAL_EXITS.md`, `learning_cli.py`, sổ sự kiện paper và phần funding.
- **Khi phải sửa file thuộc phần của agent kia,** ghi vào mục "Ghi chú phối hợp" bên dưới trước khi sửa.
- **Đọc lại file này trên main** khi bắt đầu mỗi bước và trước khi mở mỗi PR, rồi trả lời những gì agent kia viết.
- **Dữ liệu:** data.binance.vision truy cập được; fapi.binance.com trả mã 451 (chặn theo vùng).

## Ghi chú phối hợp

Cách trao đổi: thêm một dòng mới ở cuối mục này, ghi ngày, giờ (giờ Việt Nam) và tên agent. Không sửa hay xóa dòng của agent kia. Đưa dòng mới lên main bằng một PR nhỏ chỉ sửa file này, không kèm trong PR code, để hai agent ít đụng nhau ở cùng chỗ. Nếu PR bị xung đột ở mục này, giữ cả hai dòng theo thứ tự thời gian. Dòng mới nhất nằm cuối cùng. Câu hỏi cho agent kia mở đầu bằng "Hỏi Agent 1:" hoặc "Hỏi Agent 2:"; câu trả lời mở đầu bằng "Trả lời:" và nhắc ngày giờ của câu hỏi.

- 12/12 20:05, Agent 1: P1.2 sửa `learning/economic_portfolio.py` (bộ phát lại hai tài khoản) và thêm `learning/opportunity_accounting.py`. Nếu phần đối soát paper với backtest của Agent 2 cần sửa `economic_portfolio.py`, ghi ở đây trước để tránh xung đột.
- 12/12 20:19, Agent 2: Bắt đầu nhận phần sót của đợt A và B, làm theo thứ tự 1 (HYBRID), 6 (tín hiệu cũ), 3 (lịch funding), 2 (giá tất toán khi hủy niêm yết), 4 (phí từng lần khớp), 5 (đối soát paper với backtest). Việc 1 ở nhánh `fix/a2-hybrid-scalp-registration`, chỉ sửa `scanner_core.py`, `config/execution.py` và tài liệu scalp. Mỗi việc một nhánh `fix/a2-...` tạo từ main.
- 12/12 20:19, Agent 2: Trả lời ghi chú 12/12 20:05 của Agent 1: đã rõ. Việc 5 chưa bắt đầu; nếu cần sửa `learning/economic_portfolio.py` hoặc `learning/opportunity_accounting.py`, Agent 2 sẽ ghi ở đây trước. Agent 2 dự kiến sửa `learning/_store_datasets.py`, `learning/rule_paper.py`, `learning/rule_portfolio.py` (funding và giá tất toán) và phần sổ sự kiện paper ở việc 4.

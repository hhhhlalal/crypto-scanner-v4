# Kế hoạch thực hiện Crypto Scanner V4 · Alpha.37–40

**Mốc 20/12/2026 · [Alpha.36 trên main](https://github.com/hhhhlalal/crypto-scanner-v4/commit/44e90b2711a65f7bbe29a6cf4c655e5bd4c17171) · Chỉ PAPER · Chưa triển khai thử**

[Alpha.37A](ALPHA_37A.md) đã vào main qua #218. [Alpha.37B](ALPHA_37B.md) bổ sung công cụ cho mục 04–06. [Alpha.38–40](ALPHA_38_40.md) bổ sung mã nghiên cứu ngoại tuyến cho mục 07–10. Còn chờ đối chiếu tại môi trường thu thập và theo dõi 24–48 giờ trước khi mở kỳ PAPER mới.

**Mục tiêu đầu tiên** là sửa cách đo và quản trị mà vẫn bảo toàn quyết định của A. Dự trù 8 ngày công cho Alpha.37 và 10 ngày công cho phần kỹ thuật còn lại. Đây là ước lượng cho một người, chưa tính thời gian chờ kiểm định, sự cố hoặc thay đổi phạm vi. Mỗi mục là một gói công việc, có thể chia thành nhiều pull request nhỏ.

**Giữ đối chứng A** ở rr-adaptive-exit-v1, MIN_NET_RR 1,2, vùng WAVE tối thiểu 0,10 ATR, xác nhận retest và kiểm tra vốn SCALP. Giữ LONG và SHORT, một lần vào, không DCA. Xác minh cấu hình thật trước khi chạy. Sổ thử riêng 100 USDT, rủi ro tối đa 1% mỗi lệnh, ký quỹ tối đa 2,2%, sử dụng tối đa 1% độ sâu. Không thay chiến lược chính, gửi lệnh thật hay tự nâng cấp.

[Bảng theo dõi 10 công việc](ALPHA_37_40_TRACKER.html) — Tải tệp HTML và mở trong trình duyệt. Tiến độ lưu trên máy, có thể xuất và nhập JSON để chuyển máy.

## Thứ tự thực hiện

- [ ] **01 · Alpha.37A · Khóa dữ liệu đối chứng** (1 ngày, bắt đầu). Tái tạo 624 cơ hội, 473 qua cổng, 38 đăng ký và 2 lệnh WAVE đã đóng trên mẫu cũ.
- [ ] **02 · Alpha.37A · Sửa báo cáo và giờ khớp** (1,5 ngày, sau 01). B−A bằng +0,00965664R/cơ hội. Tổng hai lệnh đóng là +1,0151R và +0,4537 USDT.
- [ ] **03 · Alpha.37A · Khôi phục quản trị chính sách** (1,5 ngày, sau 01). Hai policy cùng tồn tại, chọn đúng lệnh, chạy lại không tạo bản sao, không tự thay model.
- [ ] **04 · Alpha.37B · Ghi đúng thời điểm và nguyên nhân bỏ lệnh** (1,5 ngày, sau 02, 03). Thay dữ liệu tương lai không làm đổi đặc trưng, điểm, nhóm ghép hoặc thứ hạng tại quyết định.
- [ ] **05 · Alpha.37B · Đo độ trễ và lưu độ sâu SCALP** (1,5 ngày, sau 02, 03). Phân biệt nến 1 phút cũ, thiếu xác nhận, cổng R:R, bước giá, chờ độ sâu và từ chối vốn.
- [ ] **06 · Alpha.37B · Nghiệm thu và triển khai thử Alpha.37** (1 ngày, sau 04, 05). Giữ nguyên quyết định và số dư trên cùng đầu vào. Theo dõi 24–48 giờ sau khi CI đạt.
- [ ] **07 · Alpha.38 · Chạy sổ bóng A, T1 và K2** (3 ngày, sau 06). Hai bản A phát lại giống nhau. Sổ vốn, mức rủi ro, phí, funding và trùng vị thế được đối soát riêng.
- [ ] **08 · Alpha.38 · Đánh giá mô hình và tối ưu tốc độ** (2 ngày, sau 06). Mô hình có nguồn gốc và kiểm tra ngoài mẫu, hoặc báo thiếu dữ liệu. Tối ưu chỉ qua khi kết quả giữ nguyên.
- [ ] **09 · Alpha.39 · Thử điểm vào, SL và TP** (3 ngày, sau 07). Không có hai vị thế do thay cùng lệnh. Không tự gia hạn. Không dời hòa vốn khi chốt phần chưa thực hiện.
- [ ] **10 · Alpha.40 · Kiểm định và ra quyết định** (2 ngày, sau 07, 08, 09). Chỉ trình duyệt khi đủ mẫu, hiệu quả ròng dương, vượt A và qua giới hạn rủi ro trên dữ liệu mới.

## Các mốc quyết định

| Mốc | Kết quả cần có |
|---|---|
| Ngày công 1–4 | Tách lỗi ở script nghiên cứu khỏi lỗi trong repo. Tạo kiểm thử trước khi sửa báo cáo và quản trị. Kiểm riêng lý do mỗi tác vụ học bị bỏ qua. |
| Ngày công 5–8 | Đo tín hiệu trước lọc, sổ lệnh, TA và SQLite. Chạy toàn bộ CI và diễn tập quay lui. Chỉ đề xuất triển khai PAPER khi so từng ID đạt yêu cầu. |
| Sau triển khai thử 24–48 giờ | Kiểm thời gian quét theo phút 0 và các phút còn lại, dung lượng, độ phủ, lệnh trùng, sai lệch sổ. Nếu lỗi, tắt tính năng mới và giữ dữ liệu đã ghi. |
| 14 ngày dữ liệu mới | Rà soát chất lượng, số lệnh đủ điều kiện và tốc độ tích lũy mẫu cho từng sổ. Mốc này không dùng để chọn nhánh thắng. |
| Kỳ kiểm định đã khóa | Tối thiểu 30 ngày, 30 khối có quyết toán và 200 vị thế đóng mỗi nhánh. Kiểm USDT ròng/ngày sau phí và funding, mức cải thiện so A, sụt giảm và chi phí bất lợi. Nếu thiếu bằng chứng, giữ A. |

## Tiêu chí nghiệm thu Alpha.37

- Giữ đủ 624 cơ hội làm mẫu số của E3, 473 kế hoạch qua cổng. Phân biệt trường hợp không giao dịch với thiếu dữ liệu. Trên bản chụp 20/12 lúc 08:46:59 UTC, 3 WAVE khớp gồm 2 đã đóng và 1 còn mở. Đồng bộ giờ khớp tại lúc đóng nến xác nhận.
- Bảo toàn snapshot đầu. Ghi thêm lịch sử từng lượt xét và giờ nhận dữ liệu. Thay nến tương lai không được làm đổi điểm hay thứ hạng hiện tại. Không dùng nến để giả lập báo giá L2.
- Hai policy cũ và mới cùng tồn tại. Kiểm tra khởi động lại, giải thích SKIPPED, ngăn tự áp dụng mô hình và thử lỗi bộ ghi phụ. Trên đầu vào cố định, 0 khác biệt ngoài dự kiến về giá, giờ, lượng, SL/TP, cấp vốn và sổ cái.
- Chạy kiểm thử theo nhóm rồi toàn bộ quy trình trong .github/workflows/ci.yml. Đề xuất ngừng phần đo mới nếu p95 tăng quá 10% ở nhóm tải tương đương. Dừng ngay nếu có sai lệnh hoặc lệch vốn. Không khôi phục đè bản SQLite cũ lên dữ liệu phát sinh.

## Thử nghiệm sau Alpha.37

So A với T1 bỏ TradFi và K2 lọc chi phí tối đa 0,20R theo tick hợp lệ. Nếu tài nguyên hạn chế, chạy cặp A–T1 trước. K3 chỉ dời hòa vốn khi đã chốt phần và đạt 1R nếu chia được lượng. K9 phải so với nhánh đã xử lý lệnh hết hạn đúng giờ. Mỗi thử nghiệm thay một yếu tố và dùng sổ vốn riêng.

Chốt trước chỉ số, mức cải thiện tối thiểu, số lần kiểm định, cách xử lý dữ liệu thiếu và điều kiện dừng. Đòi lợi nhuận tuyệt đối dương và vượt A theo cận dưới đã kiểm định. Giữ trần sụt giảm 10% và CVaR ngày 95% tối đa 5%. Mốc tối thiểu không bảo đảm lợi nhuận.

**Việc đầu tiên khi bắt đầu** là tạo nhánh từ main và bộ kiểm thử tái tạo lỗi trên dữ liệu ẩn danh. Không cần chờ đủ 200 lệnh để sửa hạ tầng. Chi tiết thực hiện, tệp liên quan và đầu ra từng bước có trong bảng HTML đi kèm.

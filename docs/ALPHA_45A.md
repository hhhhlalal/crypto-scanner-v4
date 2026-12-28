# Alpha.45A · Diễn tập thiết kế bằng dữ liệu giả

**Trạng thái nghiên cứu ngoại tuyến.** Mẫu này giúp phản biện [kế hoạch Alpha.41–46](ALPHA_41_46_PLAN.md). Không kết nối scanner, đọc kết quả PAPER, đăng ký kỳ hay cấp quyền cho G1, G2 hoặc G3. Kết quả luôn là `synthetic_draft_only`. Các sổ, seed, tiền và thời hạn minh họa đều đã được xem.

## Chạy từ thư mục gốc

Dùng Python với các gói trong `requirements.txt` và pytest.

```bash
python -m research.alpha45.design
python -m pytest -q tests/test_alpha45_design.py
```

Lệnh đầu in JSON và không có tùy chọn nhập biên nhận. Để thử tình huống khác, tạo đối tượng `SyntheticReview`, `Design` và gọi `draft(review, design, data=...)` với dữ liệu giả dạng byte. Các trường sai kiểu, dư trường hoặc mâu thuẫn làm phép thử báo lỗi.

## Các điều kiện đang thử

1. Mẫu đánh giá cuối có nhãn riêng `synthetic-review-example`. Kỳ 30 ngày dùng quan sát 28 ngày. Với kỳ đã định trên 30 tới 60 ngày, chỉ mốc cuối bằng ngân sách đã chọn mới được dùng. Chỉ mô phỏng nhánh `manual_design_review`. Các trạng thái khác dừng trước bước thiết kế.
2. Người xây ví dụ khai báo đúng một cơ chế, không đưa PnL vào mẫu đánh giá. Mỗi cặp cần cờ thay đổi hành động và khác biệt liên quan vốn trong cả cơ sở và stress theo quy ước [44D](ALPHA_44D.md). Các cờ gộp này không chứng minh hai loại thay đổi xảy ra trên cùng một cơ hội. Hai danh sách cặp được cung cấp sẵn, hàm không xác thực nguồn.
3. K2, T1, K3 dùng đối chứng A. K9 cần cả A và K9_0, biên so với K9_0 và chi phí riêng của sổ đó. K9 trong ví dụ nhằm thử đủ hai đối chứng. Không chọn ứng viên thật.
4. Đơn vị thiết kế là milli-USDT trên mỗi ngày lịch UTC, 1.000 milli-USDT bằng 1 USDT. Mẫu thử yêu cầu kỳ vọng ròng ứng viên dương và hơn A quá Δ₀. K9 phải hơn K9_0 quá biên riêng. Δ₁ lớn hơn Δ₀ và chỉ mô tả hiệu ứng thiết kế so với A. Chưa suy ra được toàn bộ phân phối đối thuyết từ Δ₁.
5. Mẫu giữ ngày yên lặng và chi phí vận hành. Ngày thiếu chứng cứ chặn phân tích. Dữ liệu minh họa dùng 84 ngày, Δ₀ = 5 và Δ₁ = 15 milli-USDT/ngày. Mức này chưa có phê duyệt kinh tế.
6. Phân tách ô bắt buộc và thăm dò. Với một thiết kế đã trượt trong đối số `failed`, ví dụ tiếp theo giữ ứng viên, các ô bắt buộc và dùng hai seed mới. Hai lần trượt thì dừng. Đây là kiểm tra trên lịch sử do người gọi cung cấp. Chưa có sổ lưu bền, quyền ghi độc quyền, xử lý hai tiến trình hay chống xóa lịch sử. Cần các phần này trước khi áp dụng quy tắc hai lần vào nghiên cứu thật.

## Lưới cần phản biện

| Mã | Tình huống |
| --- | --- |
| N1, N2, N3 | Biên dương tuyệt đối, biên hơn A và biên hơn K9_0. N3 chỉ dành cho K9 |
| N4, N5 | Cơ sở tốt nhưng stress ở biên, hoặc tất cả thành phần ở biên |
| N6–N10 | Phương sai gần 0, ngày thưa, lỗ theo cụm, thay đổi chế độ và đảo thứ tự các giai đoạn |
| P1, P2 | Đối thuyết cải thiện và trường hợp thiếu quyết toán dưới stress |
| P3 | K9 đạt về tiền nhưng vượt giới hạn rủi ro |
| P4, P5 | Không có khác biệt hoặc quá ít quyết toán |
| M1, M2 | Mất ngày bất lợi, đổi chương trình hoặc seed sau thất bại |

Các mã là nhãn cho tình huống cần thiết kế. Bản nháp chưa chứng minh có bộ sinh hợp lệ cho từng ô. Mức tối thiểu N1, N2, N4, P1 và N3 nếu dùng K9 chỉ kiểm cấu trúc ví dụ. Bộ kiểm định thật còn cần chốt miền bắt buộc, mô hình đối thuyết, cách xử lý nhiều lần thử và sai số đồng thời.

## Đọc dấu vết

`draft_sha256` bao phủ các đầu vào chuẩn hóa, mục tiêu, dấu băm ví dụ, các tệp Python cùng thư mục và thiết kế trượt trước nếu được cung cấp. Việc thêm mô-đun nghiên cứu làm thay đổi dấu băm. Dấu băm không chứng thực người tạo, phiên bản thư viện, dữ liệu thật hay lịch sử đầy đủ. Mẫu không thể thay khóa của [G0](ALPHA_44D.md).

`target_radius_ppm` là bán kính mục tiêu trên thang xác suất phần triệu. Ví dụ 10.000 ppm tương ứng 1 điểm phần trăm. Với 264 tỷ lệ và 2.048 đường mỗi ô, bán kính Hoeffding đồng thời 95% khoảng 4,76 điểm phần trăm. **Ví dụ chưa đủ độ chính xác.** Hàm chỉ ghi nhận mục tiêu, luôn để `precision_evaluated=false`. Cần kiểm riêng khả năng bác sai, công suất chung, chi phí và rủi ro trước mọi quyết định.

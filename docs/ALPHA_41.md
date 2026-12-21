# Alpha.41 · Đợt đầu về dữ liệu PAPER

Theo [kế hoạch Alpha.41–46](ALPHA_41_46_PLAN.md). Phần này bổ sung kiểm tra ngoại tuyến, sao lưu và theo dõi lô WAVE khi bộ ghi đã được bật. Giữ nguyên hành vi giao dịch A. Chưa nghiệm thu trên VPS và chưa mở kỳ v2. Giữ nguyên mã, cấu hình và tệp kết quả đã khóa khi tái lập v1 cũ.

## Phạm vi của report và ml

Dùng [các lệnh Alpha.38–40](ALPHA_38_40.md) trên bản sao. Cùng một sàn cấu hình, WAVE 15m, chiến lược, chính sách và thời điểm quyết định UTC trong `[start, end)` được áp dụng trước khi chia tập. `scope` của ML mô tả phần dự đoán khớp và kết quả lệnh. Phân tích hướng R6 vẫn dùng toàn bộ nhóm so sánh hợp lệ trong nhật ký cùng phạm vi. Thống kê công việc huấn luyện và đối soát tài khoản nguồn vẫn có phạm vi riêng.

- `in_scope_total = immature + eligible`. Lệnh chưa hết chân trời cộng thời gian đệm thuộc nhóm chưa đến hạn, kể cả khi đã đóng sớm.
- `eligible = verified + unverified`. Xem `excluded` để phân biệt trạng thái chưa kết thúc, nhãn ghi muộn, nến thiếu, nến đến muộn hoặc đồng hồ sai. Mẫu đến hạn bị loại vẫn nằm trong mẫu số.
- Một nến phải đóng trước hoặc đúng lúc nhận, và được nhận chậm nhất tại cuối cửa sổ. Thời điểm dùng nhãn khi chia tập còn phải chờ đủ chân trời, mốc biết nhãn, lần cập nhật hàng và nến đến cuối cùng. Bằng chứng đúng biên chia bị loại khỏi tập học trước biên. Đây là quy tắc bảo thủ vì một cập nhật muộn có thể là sửa thông tin khác.
- Cột `bars.ingested_at_ms` ghi thời điểm lưu tại máy. Không dùng nó để khẳng định độ trễ mạng hoặc tính hợp lệ của mọi tín hiệu. Kiểm tra chuỗi nến từng quyết định K9 thuộc Alpha.43.

## Nhật ký

Bộ ghi dùng đường dẫn `PAPER_OBSERVATION_PATH` hiện có và mặc định tắt. Hàng đợi gán mã phiên và số thứ tự cho mỗi lần gửi WAVE, kể cả lô rỗng. Luồng ghi lưu `wave_receipt` trong cùng giao dịch SQLite với lô. Khi tiến trình dừng bình thường, `wave_end` ghi số cuối đã thử gửi. Khi còn chạy, lô kế tiếp sau biên phải xác nhận lô cuối trong cửa sổ. Một lần `flush()` chỉ đợi ghi hết hàng đợi.

`scope.observation_continuity` trong report/quality và `observation_continuity` trong ml báo lỗ hổng, thiếu dấu kết thúc hoặc lô cũ không có bằng chứng. Thiếu bằng chứng chặn xét duyệt. Khi trùng ID, thời điểm và nội dung thì chỉ tính một lần. Khác nội dung hoặc thời điểm sẽ giữ bản đầu, ghi dấu xung đột và dừng đọc kỳ liên quan. Dữ liệu cũ vẫn dùng được để mô tả.

Số thứ tự bắt đầu tại bộ ghi. Chưa phát hiện được một phiên mất hoàn toàn trước lần ghi đầu tiên hoặc vòng quét chưa từng gọi bộ ghi. Cần tiếp tục đối soát với lịch vòng quét độc lập và thử dừng cưỡng bức trên VPS.

## Sao lưu và diễn tập phục hồi

Dùng hai tệp cùng phiên ở mốc đã ngừng ghi, sau khi hàng đợi đã thoát hết. Mỗi tệp có giao dịch đọc và SQLite backup riêng, bao gồm dữ liệu WAL đã commit. Hai tệp không có giao dịch nguyên tử chung. Nếu vẫn có nguồn ghi, phải kiểm tra lệch mốc trước khi dùng. Chọn thư mục riêng mới mỗi lần, trước ngưỡng dọn 35 ngày hoặc 512 MiB. Giữ dữ liệu ngoài Git.

```bash
python -m learning.paper_lab archive --db data/paper-copy.db --journal data/trial-observations.db --directory reports/a41-pair-001
python -m learning.paper_lab verify-archive --directory reports/a41-pair-001
python -m learning.paper_lab verify-archive --directory reports/a41-pair-001 --restore-to reports/a41-rehearsal-001
```

Tệp manifest được ghi cuối cùng. Lệnh kiểm tra đối chiếu SHA-256, kích thước, số hàng, định dạng và SQLite quick_check. Lệnh phục hồi chỉ sao chép vào thư mục mới, không ghi đè nguồn. Kết quả này chưa xác nhận số dư và funding khớp. Đối chiếu tiếp trên bản phục hồi trước khi xóa bất cứ bản cũ nào.

## Còn phải nghiệm thu

- Kiểm tra nguồn, số dư và funding chuyển tiếp trên bản sao vận hành. Đo A/A 24–48 giờ theo nhóm tải, thử mất điện, đầy đĩa và khôi phục thực.
- Hoàn thiện sổ đăng ký kỳ bền vững, kiểm soát quyền xem kết quả và chặn xem chồng kỳ. Chưa dùng các báo cáo nghiên cứu trong kỳ xác nhận.

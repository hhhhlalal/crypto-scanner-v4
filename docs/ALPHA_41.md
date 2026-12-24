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

Dùng hai tệp cùng phiên ở mốc đã ngừng ghi, sau khi hàng đợi đã thoát hết. Mỗi tệp có giao dịch đọc và SQLite backup riêng, bao gồm dữ liệu WAL đã commit. Hai tệp không có giao dịch nguyên tử chung. Nếu vẫn có nguồn ghi, phải kiểm tra lệch mốc trước khi dùng. Chọn thư mục riêng mới mỗi lần, trước ngưỡng dọn 35 ngày hoặc [trần nhật ký đã cấu hình](ALPHA_44A.md). Giữ dữ liệu ngoài Git.

```bash
python -m learning.paper_lab archive --db data/paper-copy.db --journal data/trial-observations.db --directory reports/a41-pair-001
python -m learning.paper_lab verify-archive --directory reports/a41-pair-001
python -m learning.paper_lab verify-archive --directory reports/a41-pair-001 --restore-to reports/a41-rehearsal-001
```

Tệp manifest được ghi cuối cùng. Lệnh kiểm tra đối chiếu SHA-256, kích thước, số hàng, định dạng và SQLite quick_check. Lệnh phục hồi chỉ sao chép vào thư mục mới, không ghi đè nguồn. Kết quả này chưa xác nhận số dư và funding khớp. Đối chiếu tiếp trên bản phục hồi trước khi xóa bất cứ bản cũ nào.

## Đợt hai · Quản lý kỳ trên một máy

Mọi tiến trình phải cùng dùng một sổ SQLite. Mặc định là `paper-review.sqlite3` cạnh `LEARNING_DB_PATH`. Khi chạy nhiều thư mục, đặt cùng một đường dẫn tuyệt đối `PAPER_REVIEW_REGISTRY` trên đĩa cục bộ cho cả dịch vụ, dashboard và CLI. Khi biến này đã đặt nhưng không đọc được sổ, các đường báo cáo được bảo vệ sẽ từ chối xuất. Giữ sổ và ảnh chụp ngoài thư mục công khai, chỉ cấp quyền cho tiến trình đánh giá. Các chốt trong ứng dụng không thể ngăn người có quyền trực tiếp mở SQLite, mã cũ, tệp lưu hoặc thay biến môi trường.

- `register` dành trước khoảng UTC trong giao dịch SQLite. Kỳ chồng lấn bị từ chối cả khi đổi tên tệp khóa hoặc kỳ trước đã xong. Các kỳ v1 cũ chưa có trong sổ phải giữ riêng với mã và tệp gốc. Đối chiếu thủ công lịch sử trước khi đăng ký, không tạo lại kỳ đã xem.
- `evaluate` kiểm tra khóa, cấu hình và thời gian, dành lượt trước khi phát lại. Nếu tiến trình chết, sau 60 phút chạy lại với chính cặp ảnh chụp và nhật ký đó. Tiến trình mất quyền không thể ghi kết luận. Nếu đánh giá chạy lâu hơn 60 phút, nó cũng bị từ chối ghi. Dữ liệu phải nằm trên hệ thống tệp hỗ trợ liên kết cứng cho bước xuất tệp độc quyền.
- Kết luận được lưu trong sổ trước khi xuất. Khi mất tệp, dùng `periods` để lấy mã kỳ rồi `restore-lock` hoặc `export-result` vào đường dẫn mới, không tính lại. Không dùng kết quả cho tự động đổi chính sách.
- Khi có kỳ chưa kết luận, tạm ẩn các API dữ liệu dashboard và agent, báo cáo PAPER, thông báo chuyển trạng thái, bảng log tiền và lệnh xuất không xác định được khoảng. Các API health vẫn hoạt động. Báo cáo `report` và `ml` bị chặn nếu chồng kỳ. Chỉ dùng tài khoản vận hành có quyền đọc số liệu sức khỏe, không cấp quyền đọc bản sao thô, diễn giải đầu ra từ nguồn khác hoặc chạy báo cáo ngoài quy trình.
- `quality` đối chiếu số dư đầu và cuối kỳ, kể cả bút toán biết muộn, báo số khoản funding đang chờ từ trước kỳ và trong kỳ. Đối chiếu các khoảng 15 phút có bằng chứng quét độc lập với mã phiên quét WAVE, kể cả không có lệnh. Thiếu cả hai nguồn vẫn cần giám sát ngoài tiến trình. Trường hợp chưa xác minh phải giữ A.

```bash
python -m learning.paper_lab health --db reports/a41-rehearsal-001/paper.db
python -m learning.paper_lab periods
python -m learning.paper_lab restore-lock --digest "$DIGEST" --output reports/recovered-lock.json
python -m learning.paper_lab export-result --digest "$DIGEST" --output reports/recovered-result.json
```

## Nghiệm thu vận hành còn lại

Đối chiếu commit, cấu hình và sổ vốn trên bản sao của VPS. Đo A/A 24–48 giờ theo nhóm tải, thử mất điện, đầy đĩa và khôi phục thực. Các kiểm thử bằng cơ sở dữ liệu tạm chỉ xác minh phần mềm. Chưa mở G0 hoặc kỳ xác nhận v2.

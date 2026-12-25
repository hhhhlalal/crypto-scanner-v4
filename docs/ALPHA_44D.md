# Alpha.44D · Điều hành G0 trên PAPER

G0 đo tần suất cơ chế thay đổi hành động và cấp vốn. Kết quả chỉ phục vụ cân nhắc thiết kế Alpha.45. Không mở xác nhận, thay chính sách A, xếp hạng, tự thăng hạng hay gửi lệnh.

## Trước khi mở kỳ

Xem thêm [kiểm tra trước G0](ALPHA_44E.md) để phát hiện sớm ngày thiếu dữ liệu, lỗi nhật ký, tài khoản chưa đối soát hoặc ổ lưu trữ thiếu chỗ.

1. Chốt cùng phiên bản đã kiểm thử trên máy đo và máy phân tích. Giữ cấu hình A trong [kế hoạch](ALPHA_41_46_PLAN.md) và `SCANNER_COMMIT_SHA` thật. Xác minh nguồn, sao lưu và thử phục hồi theo [Alpha.41](ALPHA_41.md). Không đổi phiên bản giữa kỳ.
2. Chỉ đăng ký sau khi [A/A](ALPHA_44A.md) có biên nhận `paper-aa-v3` đạt `ready`. Khi chuyển từ v1/v2 hoặc đổi commit, đo lại cả hai phiên. Nếu `collect` và phiên đã đóng, đo lại phiên cần thay bằng tệp mới. Kiểm tra cả hai nhóm `first` và `rest` theo mốc đã trừ thời gian chờ nến, p95 thời gian, phân vị số mã, số vòng lệch nhãn cache, lỗi ghi và đối soát trước khi đăng ký. Mã băm kiểm tra tính nhất quán của biên nhận, không chứng thực người tạo.
3. Dùng chung **một** sổ đăng ký `paper-review.sqlite3` giữa scanner, API và các lệnh phân tích. Nếu dùng `PAPER_REVIEW_REGISTRY`, đặt cùng đường dẫn tuyệt đối đến sổ hợp lệ. Một bản sao cũ trên máy khác không bảo vệ máy đang chạy. Giữ quyền truy cập thư mục giới hạn, sao lưu cả sổ và khóa. Các lệnh dưới đây chạy trong tiến trình riêng, ngoài vòng quét. Tạo thư mục `reports` riêng ngoài Git.
4. Chọn `START_MS` là nửa đêm UTC trong tương lai tính bằng mili giây Unix. Ngân sách mặc định 30 ngày, có thể ấn định trước từ 30 đến 60 ngày. Giữ cả khoảng đã đăng ký kể cả khi dừng sớm. Kỳ v1 và G0 không được chồng lấn.

```bash
python -m learning.paper_lab.g0 register --aa reports/aa.json --lock reports/g0.json --start-ms "$START_MS" --budget-days 30
DIGEST=$(python -c 'import json; print(json.load(open("reports/g0.json"))["sha256"])')
```

Lưu `DIGEST` độc lập ngay sau đăng ký. Khóa ghi mã băm biên nhận A/A, cấu hình, commit, chương trình Python dưới `learning/`, cặp đối chiếu, kịch bản stress và các mốc. Không sửa tệp để mở khóa. Khi có kỳ đang mở, báo cáo hiệu quả thông thường bị chặn theo cơ chế Alpha.41. Lệnh `python -m learning.paper_lab health --db reports/d14/paper.db` vẫn dùng được.

## Ghi và kiểm tra đúng mốc

Bật bộ ghi PAPER theo [44A](ALPHA_44A.md) trước thời điểm bắt đầu. Giữ cả các vòng không tín hiệu. Tạo bản sao nhất quán của PAPER và nhật ký sau mỗi mốc, có dấu kết phiên hoặc biên nhận kế tiếp. Sao lưu trước khi bị dọn sau 35 ngày hoặc chạm [trần nhật ký đã cấu hình](ALPHA_44A.md). Khi cần nối nhiều nhật ký, lặp lại `--journal` với các bản lưu gốc. Ảnh PAPER phải bao phủ cả khoảng. Tính theo ngày quyết định UTC từ đầu kỳ, cận cuối loại trừ.

```bash
python -m learning.paper_lab.g0 review --lock reports/g0.json --digest "$DIGEST" --day 14 --db reports/d14/paper.db --journal reports/d14/journal.db
python -m learning.paper_lab.g0 review --lock reports/g0.json --digest "$DIGEST" --day 28 --db reports/d28/paper.db --journal reports/d14/journal.db --journal reports/d28/journal.db
python -m learning.paper_lab.g0 review --lock reports/g0.json --digest "$DIGEST" --day 30
python -m learning.paper_lab.g0 history --digest "$DIGEST"
```

| Mốc | Phạm vi và cách đọc |
| --- | --- |
| 14 | Chỉ chất lượng, số lượng đăng ký, đã đến hạn, thiếu nhãn, nến muộn và mã lỗi. Giữ ca chưa đến hạn riêng. |
| 28 | [Sáu cặp cùng cơ hội](ALPHA_44B.md), số đếm theo ngày UTC và tổng, cả [cơ sở và stress](ALPHA_44C.md). Đọc K2 trước, phân biệt chi phí trên 0,20R và sai bước giá. T1 giữ UNKNOWN và loại TradFi đã nhận diện. |
| 30 | Chỉ đọc kết quả ngày 28 đã lưu. Không thêm hai ngày mới, không phát lại. |
| Mốc cuối nếu đã khóa trên 30 ngày | Chỉ khi ngày 30 trả về `continue_precommitted`. Dùng lệnh giống ngày 28 với `--day` đúng ngân sách, ảnh chụp mới và toàn bộ nhật ký cần thiết. |

`stop` chấm dứt kỳ khi có lỗi bằng chứng, phiên bản nguồn, nhật ký, đối soát hoặc phát lại. Ngày không có cơ hội vẫn có số đếm bằng 0 nếu đủ bằng chứng quét. Không thay ngày mất bằng số 0. Số liệu ngày 14 được giữ nguyên khi ngày 28 có thêm ca đến hạn. Mỗi lần kiểm tra lại phải khớp phần nhật ký đã khóa trước đó.

Để có cơ sở bàn tiếp, cùng một cặp phải có thay đổi hành động và có thay đổi liên quan vị thế được cấp vốn trong cả hai kịch bản. Hai loại thay đổi có thể nằm ở các cơ hội khác nhau. K9 cần cả đối chiếu với A và K9_0. K9_0 chỉ làm đối chứng. Thiếu tương phản thì `descriptive_only` và đóng kỳ. Khi có tương phản, chỉ tiếp tục đúng ngân sách đã chốt hoặc kết thúc ở `manual_design_review`. Dù có một hay nhiều thay đổi, vẫn phải thẩm định riêng khả năng thiết kế và cỡ mẫu ở Alpha.45. Không có ngưỡng 15/20 lệnh, ước lượng lợi nhuận hay lựa chọn tự động.

## Sự cố và phục hồi

- Mã thoát 0 khi lệnh hoàn tất, 2 khi lỗi đầu vào, mốc, quyền xử lý hoặc lưu trữ, 3 khi kết quả là dừng. Đọc trường `status` để xác định kết luận. Xem lại bằng `history` không cần ảnh chụp. Chạy lại mốc đã hoàn tất chỉ trả biên nhận cũ.
- Sau khi nhận quyền tính, tiến trình có 60 phút. Nếu gián đoạn, giữ nguyên ảnh chụp và nhật ký, chỉ thử lại cùng bằng chứng sau khi hết hạn. Tiến trình cũ không thể ghi đè. Tệp khóa hỏng có thể tái xuất bằng `python -m learning.paper_lab restore-lock --digest "$DIGEST" --output reports/restored.json`. Khi đã đóng, dùng `export-result` với cùng tham số và tệp đích mới để lấy kết luận cuối.
- Khi mất dữ liệu không thể phục hồi hoặc buộc phải đổi phần mềm, người vận hành có thể đóng vĩnh viễn bằng `python -m learning.paper_lab.g0 abort --digest "$DIGEST"`. Lệnh giữ lịch sử và không trả lại khoảng thời gian đã dùng.
- Sau khi đóng, lệnh có khoảng ngày `paper_lab report` và `paper_lab ml` vẫn chặn dữ liệu G0. Các giao diện vận hành thông thường trở lại quy tắc của Alpha.41. Cơ chế che báo cáo không thay thế kiểm soát truy cập trực tiếp vào SQLite, bản sao hay máy khác.

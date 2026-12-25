# Alpha.44E · Kiểm tra trước G0

Dùng bản sao tĩnh của một phiên ON đã đóng. Giữ nguyên SHA và cấu hình trong cả hai lần đo và khi phân tích. Xem [44A](ALPHA_44A.md) về số thứ tự, dấu cuối cho OFF/ON và đối chiếu cấu hình. Không dùng biên nhận của phiên bản cũ để mở kỳ mới.

## Chạy ngoại tuyến

1. Dùng [archive của Alpha.41](ALPHA_41.md) để tạo thư mục có `manifest.json`, `paper.db` và `journal.db`. Giữ bản gốc. Thử phục hồi riêng bằng `verify-archive --restore-to` ở thư mục mới.
2. Dùng thư mục lưu trữ có manifest làm đầu vào. `preflight` kiểm tra SHA-256, kích thước, bảng, số dòng và trạng thái SQLite trước khi phân tích. Không chấp nhận tệp kèm WAL, SHM hay rollback journal. Không trỏ đến tệp đang ghi.
3. Đặt `START_MS` và `END_MS` theo mili giây Unix UTC, lấy đầu và loại cuối. Ví dụ, để đọc một ngày đầy đủ, chọn hai mốc nửa đêm UTC liên tiếp bên trong khoảng đo. Giới hạn một lần đọc là 60 ngày, đến thời điểm bắt đầu sao lưu. Không kết luận từ ngày đang dở.
4. Có thể kiểm tra một ổ đĩa dự định dùng để chứa toàn bộ dữ liệu. Bỏ `--storage-dir` khi máy phân tích không có ổ đó. Lệnh chỉ đọc dung lượng trống tại chỗ. Không nhập URL, không kết nối máy khác.

```bash
python -m learning.paper_lab preflight \
  --directory reports/on \
  --start-ms "$START_MS" --end-ms "$END_MS" \
  --budget-days 30 --journal-max-mib 49152 \
  --storage-dir "$STORAGE_DIR"
```

Lệnh xuất JSON ra màn hình, không có cờ đăng ký kỳ, không ghi vào sổ, không thay đổi trần thật và không trả PnL. Mã thoát 0 cho biết báo cáo đã được lập. Lỗi đầu vào trả mã 2. Xem trường `status` của báo cáo.

- `review` có điểm cần kiểm tra trong `issues`.
- `no_issues_detected` cho biết các kiểm tra trong phạm vi này không báo lỗi. Vẫn cần nghiệm thu A/A và người vận hành duyệt riêng theo [44D](ALPHA_44D.md). Không có thêm ngưỡng A/A.

## Đọc kết quả

| Trường | Phạm vi và cách xử lý |
| --- | --- |
| `days[].coverage` | `complete` khi ngày UTC có đúng 96 khoảng độc lập khác nhau, đúng mốc và không trùng. `incomplete` khi thiếu hoặc trùng. `partial_day` khi chỉ chọn một phần ngày, `expected` chỉ tính khoảng nằm trọn trong cửa sổ. |
| `missing_ms`, `duplicates` | Mốc thiếu trong `wave_scan_intervals` và số bản ghi trùng của đúng sàn, chiến lược, chính sách. Không suy đoán nguyên nhân nếu không có log. |
| `unobserved_ms` | Khoảng đã ghi trong PAPER nhưng không tìm thấy WAVE tương ứng qua thời điểm quét ở `scan_id`. `continuity` kiểm tra thêm biên nhận WAVE, lô bị mất và dấu cuối. |
| `registered` | Số đăng ký quan sát được theo ngày quyết định, không phải lệnh khớp. Ngày đủ chứng cứ và không có đăng ký trả 0. Ngày thiếu, dở hoặc không đối chiếu được trả `null`. Luôn xem lỗi liên tục, lỗi ghi và nguồn trước khi sử dụng. |
| `cycles` | Theo từng ngày là số vòng trong cửa sổ. Khối `cycles` cấp báo cáo kiểm tra toàn bộ tệp ON. `losses` lấy cực đại của từng bộ đếm cộng dồn kể cả dấu cuối, không cộng lặp hoặc quy lỗi vào một ngày. Tệp thiếu dấu hoặc có nhiều lần khởi động phải xem lại. |
| `clock_errors`, `invalid_bar_clock`, `bars_after_cutoff` | Lỗi thời gian của lượt quét hoặc đầu vào WAVE, nến lưu trước khi đóng hoặc thiếu thời điểm hợp lệ, nến được lưu sau cận cuối của ngày đã chọn. Nến 15 phút cùng sàn gán theo giờ đóng. Thời gian ghi tại máy không cho biết nguyên nhân trễ hoặc độ trễ mạng. |
| `ledger` | Đối soát sổ so với tài khoản trong bản sao và biến động trong từng khoảng. `pending_funding` tách khoản từ trước khoảng và trong khoảng còn chờ tại cuối khoảng. Không cộng các số dư chờ qua nhiều ngày. |

## Ước tính đĩa

Các trường dung lượng trả về byte, trừ tùy chọn có đơn vị MiB. Dự toán dùng số lớn hơn giữa 1,34 MiB × 36 lô/giờ × 24 giờ và tổng byte WAVE lớn nhất quan sát trong một ngày. Dùng `--paper-growth-mib-day` để khai báo mức tăng DB PAPER theo MiB/ngày. Mặc định 0 chỉ tính kích thước hiện tại của DB.

- `journal_capacity` so dự toán nhật ký cả kỳ với `--journal-max-mib`, mặc định theo `PAPER_OBSERVATION_MAX_MIB` hoặc 4096. Cấu hình dự toán không đổi cấu hình scanner.
- `estimated_total_bytes` cộng tệp chính, DB PAPER, WAL nhật ký theo trần cộng một lô, bản lưu tích lũy ngày 14/28 và chỗ phục hồi một cặp cả kỳ. Ngày 30 chỉ đọc lại ngày 28. Nếu ngân sách trên 30 ngày, dự trù thêm bản lưu cuối. Từ 35 ngày phải lập phương án lưu trước khi dọn.
- `storage_unchecked` nghĩa là chưa đo chỗ trống, `storage_capacity` nghĩa là ổ chỉ định thiếu chỗ theo dự toán. Chừa thêm dự phòng cho trang và chỉ mục SQLite, WAL của DB PAPER, tệp tạm, thay đổi tải, nhiều ổ đĩa và dung lượng tăng ngoài dự tính. Không xóa dữ liệu để ép qua kiểm tra.

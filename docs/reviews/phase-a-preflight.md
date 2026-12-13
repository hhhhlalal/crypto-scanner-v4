# Giai đoạn A · Kiểm tra lô dữ liệu và cấp vốn mô phỏng

## Thu một lô riêng

Chạy ở nơi truy cập được luồng công khai Binance USD-M, không cần khóa giao dịch.
Chọn thư mục mới cho mỗi lần. Dữ liệu và SQLite chỉ nằm trong thư mục thử.

Sau #177, nhập một trong hai dạng `BTC/USDT` hoặc `BTC/USDT:USDT`.
Không nhập hai tên của cùng một mã trong một lô. Lệnh thu chuyển tên
sang mã đầy đủ khi truy vấn CCXT và ghi cùng một mã ngắn cho báo giá và
cơ hội. Đối chiếu `requested_symbols`, `ccxt_symbols` và `symbols` trong
`capture-registration.json`. Chỉ dùng hợp đồng vĩnh cửu thanh toán bằng USDT.

```bash
export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=true
batch="$(mktemp -d)/sample"
python -m portfolio_research capture --symbols BTC/USDT ETH/USDT --seconds 60 --output "$batch" &&
python -m ops.capture_quality "$batch"
```

Trình thu có thể thoát với mã 0 dù không nhận được báo giá. Xem mã thoát
của bước thứ hai và giữ cả `receipt.json` lẫn báo cáo kiểm tra.

- **1 · quarantine**. Giữ lô gốc để tìm nguyên nhân. Không trộn với lô đạt
  hoặc sắp xếp lại các bản tin. Xem `blocking_reasons` cho lỗi nguồn, đồng hồ,
  báo giá trùng hoặc quá cũ, thiếu quan sát, thiếu báo giá sau quan sát,
  khoảng trống và quy tắc hoặc độ sâu thiếu ở ứng viên được chấp nhận.
- **0 · replay_input_only**. Lô đủ điều kiện thử đọc và phát lại. Đọc thêm
  `observations` theo mã, đặc biệt số ứng viên được chấp nhận và số bản thiếu
  quy tắc, độ sâu. Lô không có tín hiệu vẫn dùng được để kiểm tra đường thu.
  Kiểm tra đối chiếu nội bộ không xác thực danh tính máy thu hay chứng minh
  luồng liên tục. Độ giãn bản tin chỉ là thống kê. Không suy ra mất gói từ
  khoảng nhảy update ID của bookTicker.

Công cụ chỉ đọc, dùng cấu hình tuổi báo giá đã đóng băng, kiểm tra bộ
ứng viên của ba phương pháp ở hai chiều và đối chiếu bản ghi gốc với
cohort. Nó không thay bước kiểm tra phiên bản engine lúc phát lại.
Giá và khối lượng tốt nhất không chứng minh độ sâu toàn sổ. Luồng này
chưa có bằng chứng quyết toán funding. Cả hai trạng thái đều trả
`eligible_for_economic_evidence=false`.

## Đối chiếu độc lập cho Agent 1

```bash
git rev-parse HEAD
python -m tests.a2_a1_acceptance
python -m tests.a2_phase_a_audit
python -m tests.a2_money_audit
python -m pytest -q tests/test_a2_capture_quality.py tests/test_research_capture.py tests/test_a2_phase_a_funding.py
```

Chạy trên nhánh tích hợp chứa cả bộ kiểm tra và thay đổi cấp vốn. Ghi
SHA, số trường hợp sai và lý do. Bộ kiểm tra độc lập trả mã 1 khi còn
lỗi. Kiểm tra các lệnh được cấp vốn thực tế trong replay cho cả hai
nhánh, LONG và SHORT, tại 2, 10, 50, 100 USDT. Không sửa tiêu chí để
làm xanh báo cáo. Đối chứng đủ dữ liệu ở 100 USDT phải khớp đúng một
lệnh. Bổ sung riêng các ca quy tắc xung đột, dấu thời gian sát biên,
chốt một phần, giữ cơ hội nghiên cứu và đối chiếu sau khi khởi động lại.

Mốc lịch sử trước #162 tại main `e142a03` có 76/112 tổ hợp sai. 16 ca chỉ có bước lượng.
Năm nhóm còn lại có 12 ca mỗi nhóm gồm thiếu nguồn, nhận muộn, hết hạn,
sai mã và thiếu độ sâu. Đây là số trường hợp mô phỏng, không phải tỷ lệ
lệnh sai ngoài thị trường.

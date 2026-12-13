# Biên bản nghiệm thu A.1 · Agent 2 · 13/12/2026

**Chưa nghiệm thu để chạy paper liên tục 24–72 giờ.** Mốc kiểm tra là
[main fe2e56f](https://github.com/hhhhlalal/crypto-scanner-v4/commit/fe2e56f7a409e339ad90a90445311c2a9c0c0534)
sau #171–#174. Tiếp tục thử ngoại tuyến. Chưa dùng kết quả để đánh giá lợi nhuận.

## Bằng chứng trên bản tích hợp

| Kiểm tra | Kết quả |
|---|---|
| Toàn bộ pytest trên main | 2.332 kiểm thử và 90 ca con đạt, 27 cảnh báo trên Python 3.12.16. Kiểm thử bổ sung bên dưới chạy riêng. |
| Cấp vốn và sổ tiền | 112/112 và 65/65 đạt. Quy tắc OKX đầy đủ bị từ chối trên cả hai nhánh. Hai nhánh đều cấp vốn cho đối chứng hợp lệ. |
| R8, dùng lại kết nối | 1.000 và 10.000 sự kiện. Mã băm trạng thái bắt đầu bằng `a060da1c` và `afe1b03c`, khớp kết quả Agent 1. Mở lại và tính lại đều khớp. Có tác vụ khác chạy đồng thời nên không so tốc độ. |
| Kiểm thử bổ sung của Agent 2 | 9/13 ca **không đạt**. Hai lần chạy trả cùng kết quả JSON. Đây là các ca chủ động thử điều kiện biên, không phải tỷ lệ lỗi của giao dịch. |
| Thu công khai BTC và ETH | Lỗi DNS ở môi trường kiểm tra, 0 báo giá. Bước kiểm tra trả 1 và cách ly lô. Chưa có bằng chứng chạy thị trường thật. |

### Chạy lại

Dùng Python 3.12 và CCXT 4.5.97 như lần kiểm tra này. Ghi rõ phiên bản nếu khác.
Chạy trên nhánh tích hợp có bộ kiểm tra độc lập. Chỉ dùng SQLite tạm và dữ liệu
giả lập. Bài thử độc lập trả mã 1 nếu còn ca sai, không tự chạy trong pytest.

```bash
export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false
git rev-parse HEAD
python -m tests.a2_a1_acceptance
python -m tests.a2_phase_a_audit
python -m tests.a2_money_audit
python -m pytest -q tests/test_a1_contract_identity*.py tests/test_a1_wrong_contract_capital.py
python -m pytest -q tests/
```

## P0 · A1a · Tra đúng hợp đồng và giữ cùng mã suốt luồng thu

`tests/test_a1_contract_identity_pipeline.py` tự nối hậu tố khi tra thị trường.
Bài kiểm tra mới gọi trực tiếp hàm tra cứu của CCXT trên danh mục giả lập.
Mỗi lô có 4 báo giá và 2 tín hiệu được chấp nhận, nhưng cả 4 lô đều bị cách ly.

| Máy khách | Mã người dùng nhập | Điều tái hiện được |
|---|---|---|
| binance | BTC/USDT | Khi có cả spot và swap, CCXT chọn spot. Không có quy tắc USD-M dùng được. |
| binanceusdm | BTC/USDT | Không tìm được bước lượng trong danh mục chỉ chứa mã đầy đủ. |
| binance và binanceusdm | BTC/USDT:USDT | Tra đúng swap. Báo giá và phạm vi giữ mã đầy đủ, còn cơ hội mang BTC/USDT. Kiểm tra trả `invalid_or_unsealed_capture` dù đọc lại cohort thành công. |

ETH tái hiện tương tự. Đối chiếu `ops/research_capture.py`, `learning/dataset_identity.py`,
`learning/market_producers.py`, `ops/capture_quality.py` và các hàm tải dữ liệu.

**Việc của Agent 1.** Phân giải mã USD-M cho mọi truy vấn dữ liệu bằng danh mục
sàn. Dùng cùng một mã đã xác nhận cho phạm vi, báo giá, cơ hội, nhận diện ứng
viên và báo cáo. Giữ mã gốc để truy vết. Chặn các bí danh trùng một hợp đồng
trong cùng lô. Không cắt hậu tố tùy tiện hoặc nới kiểm tra danh tính.

Trong đối chứng tạm, tra quy tắc bằng mã đầy đủ và dùng cùng tên ngắn cho luồng
USD-M đã xác minh giúp 4/4 lô qua, mỗi nhánh khớp 2 lệnh. Dữ liệu nến, thanh
khoản và luồng lệnh ở đây đều giả lập. Chưa sửa mã vận hành.

## P0 · A1b · Từ chối dữ liệu mâu thuẫn hoặc thiếu bằng chứng

Với cấu hình mặc định, mỗi ca dưới đây đều khớp 1 lệnh mỗi nhánh và ghi nhận
biến động tiền trong cơ sở dữ liệu mô phỏng.

- `spot_flag` có `spot=true`, `contract=false` nhưng thiếu `type`.
  `_collector_metadata.market_identity` bỏ hai cờ này, làm mất thông tin spot.
- `no_contract_size` thiếu `contractSize`. `market_execution_rules` tự dùng
  1, khiến cổng xem dữ liệu thiếu là đủ. Phải có nguồn xác nhận hệ số.
- `conflicting_type` có cả `market_type=swap` và `type=spot`.
  `learning/contract_identity.declared` chọn giá trị thứ nhất, bỏ qua mâu thuẫn.

Khi tắt `PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH`, thêm hai ca sai. Quy tắc OKX
thiếu nguồn và quy tắc sai tài sản thanh toán vẫn được cấp vốn. Không tắt cổng
để vượt kiểm tra. `check_contract_rule` có thể trả lỗi thiếu trường trước khi
so sánh sàn, còn `capital_eligibility` chỉ chặn một số lý do khi tắt cổng.

**Việc của Agent 1.** Bảo toàn các cờ nhận diện, kiểm tra mâu thuẫn trước khi
áp dụng chế độ tương thích, không tự điền hệ số thiếu. Giữ lý do từ chối
và dấu vết nghiên cứu. Với đầu vào sai, không có vị thế được cấp tiền, ký quỹ
hoặc bút toán làm thay đổi số dư. Kiểm tra thêm LONG/SHORT, chốt một phần và
khởi động lại.

## A1c · Tính ổn định của kiểm thử và điều kiện mở chạy thử

Trong lần kiểm thử tập trung đầu tiên, 158/159 đạt. Lần thử 45 ca nhận diện
sau đó lỗi ở hai biến thể khác. Cả ba lần lỗi đều thiếu báo giá ETH sau quan
sát. Chạy riêng 7 ca pipeline đạt hết. Trong `tests/test_research_capture.py`,
báo giá cuối theo lịch chờ 20 ms có thể đến trước khi ghi xong quan sát.
Đồng bộ nguồn thử với thời điểm ghi xong thay vì tăng khoảng chờ cố định.
Bộ kiểm tra độc lập dùng `asyncio.Event` cho bước này.

**Agent 2 kiểm tra lại** trên SHA mới sau khi Agent 1 gửi từng PR. Yêu cầu
13/13 ca mới, 112/112 và 65/65 ca cũ, chạy lại toàn bộ kiểm thử và kiểm tra
CI trên bản tích hợp. Kế tiếp thu một lô ngắn tại máy kết nối được Binance
công khai. Xác nhận đủ từng mã, không có khoảng trống và có báo giá sau quan
sát. Đối chiếu phát lại trước và sau khởi động lại rồi mới quyết định chạy dài.
Trạng thái `replay_input_only` không xác nhận quyết toán funding hay lợi nhuận.

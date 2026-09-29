# Alpha.24 — funding/OI có nguồn và cửa sổ đo

## Bật và kiểm tra

Sau khi cập nhật nhánh này, thêm vào `.env` rồi khởi động lại dashboard hoặc scanner:

```dotenv
DERIVATIVE_OBSERVER_ENABLED=true
DERIVATIVE_OBSERVER_INTERVAL_SECONDS=60
DERIVATIVE_OBSERVER_MAX_SYMBOLS=5
```

`python agent_web_app.py`: vào tab Scalp, xem bảng **Funding / Open Interest**.
Worker dùng danh sách coin theo dõi; scanner `python main.py` dùng coin từ vòng quét
mới nhất. Vòng đầu của scanner có thể chưa có danh sách, worker sẽ thử ở vòng sau.
Mỗi vòng tối đa 5 coin mặc định; giới hạn cấu hình 1–10 coin, chu kỳ 30–3600 giây.
Worker mặc định tắt, không gọi dữ liệu production nếu cấu hình testnet hoặc sàn khác
Binance. Không cần API key có quyền đặt lệnh.

API `GET /api/market_observations` có thêm trường `derivatives`: trạng thái worker,
heartbeat, danh sách snapshot và chất lượng từng nguồn. Đọc API không gọi API sàn.

## Đọc bảng đúng nghĩa

- Funding giữ giá trị rate gốc và timestamp cập nhật nguồn. Mốc thanh toán kỳ tiếp
  theo **không** được dùng làm timestamp của snapshot.
- Kỳ funding có nhãn nguồn: `exchange`, `history` hoặc `default`. Giá trị mặc định
  không được trình bày như kỳ đã xác nhận từ sàn.
- OI giữ `amount` hoặc `quote_value`. Chỉ tính biến động trên cùng một trường/đơn vị
  xuyên suốt cửa sổ, không lấy quantity ở đầu rồi lấy giá trị tiền ở cuối.
- 6 điểm cách nhau 5 phút tạo cửa sổ **25 phút**, không phải 24 giờ. Timestamp, hai
  đầu cửa sổ và độ dài thực được lưu cùng số liệu. Trùng timestamp khác giá trị,
  thiếu mốc thời gian, dữ liệu tương lai hoặc khoảng thiếu sẽ chặn tính change.
- Nguồn funding quá 5 phút và OI quá 10 phút được gắn `stale`; timestamp tương lai
  là `future`, thiếu là `missing`. Tuổi tính lại trên mỗi lần đọc API.
- Cache được tải lại không làm mới timestamp nguồn. Heartbeat mới không đảm bảo
  funding hoặc OI mới. Khi tắt worker, dữ liệu đã lưu vẫn có thể xem với nhãn OFF.

Đây là dữ liệu **shadow**. Chưa ghép biến động giá theo cùng cửa sổ OI, chưa kết luận
short-covering/long-unwinding từ bảng này. Chưa đưa funding/OI mới vào điểm crowd,
lọc lệnh, phân bổ vốn hoặc huấn luyện. Các tính năng giao dịch sẵn có giữ vai trò riêng.

## Tải hệ thống và lưu trữ

Worker chạy ngoài đường xử lý bid/ask, tái sử dụng cache và rate limiter của collector.
Không phải thread/process riêng; chi phí API và SQLite vẫn cần đo trên VPS thực tế.
Mỗi vòng giới hạn timeout 30 giây. Lỗi network ghi trạng thái error, không tạo giá trị
giả hoặc chặn xử lý lệnh. Chỉ giữ snapshot mới nhất, không tăng lịch sử vô hạn.
Chạy một ứng dụng làm nguồn dữ liệu chính cho mỗi database để tránh trùng request.

Rate limiter đã được sửa để hoàn lại semaphore khi task bị hủy trong lúc chờ giãn
cách request. Điều này tránh mất dần suất request sau timeout hoặc shutdown.

## Nền tảng và kiểm chứng

- Mang đầy đủ Alpha.23 và bản sửa Windows vào nhánh hướng `main`: đóng SQLite
  checkpoint/replay bằng `contextlib.closing`, không phụ thuộc garbage collector.
- Test offline kiểm tra cửa sổ OI, đơn vị, duplicate, gaps, source age, cache cũ,
  testnet/disabled, network failure, shadow không tạo trade và cancellation.
- Dashboard kiểm tra escape text, funding bằng 0 và chặn hiển thị OI change cũ
  như dữ liệu dùng được. CI giữ đủ Linux/Windows; không bỏ test lỗi để làm xanh.

Tham chiếu field nguồn: [Binance USD-M Market Data](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data),
các mục Mark Price và Open Interest Statistics.

## Bước sau

Ghép giá/OI theo cùng timestamp, chuẩn hóa funding theo kỳ đã xác nhận, thêm taker
flow có cửa sổ rõ ràng. Sau đó mới lưu lịch sử có retention và đánh giá giả thuyết
ngoài mẫu. Tự học hằng ngày và tự promote model chưa được bật ở đợt này.

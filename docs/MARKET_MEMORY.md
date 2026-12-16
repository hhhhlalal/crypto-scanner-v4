# Alpha.23 — bước đầu của roadmap phát triển bot

Đợt này bổ sung công cụ kiểm chứng và quan sát, kế thừa single-entry của PR #39.
Vẫn chỉ giao dịch paper, không DCA, không tự bật tiền thật hoặc tự promote model.
Đây là phần đầu R1/R2; chưa hoàn tất toàn bộ roadmap 12 tuần.

## Kiểm tra sản phẩm

1. Dùng một database paper dành riêng cho scalp; sao lưu dữ liệu đang dùng trước khi thử.
2. Mở dashboard bằng `python agent_web_app.py`, vào tab **Scalp** và bấm **Quét Scalp 5m**.
3. Bảng **Bộ nhớ thực thi & quan sát thị trường** hiển thị xu hướng EMA, độ giãn theo ATR,
   giả thuyết, tuổi nến và các trường còn thiếu. Chỉ dùng nến đã đóng tại thời điểm tính TA.
4. Funding/OI/taker chưa có mốc nguồn phù hợp được hiển thị **UNKNOWN**, không thay bằng số 0.
   Đây là quan sát từ giá/volume; chưa phải hệ thống tâm lý thị trường đầy đủ.
   Bảng cập nhật theo lần quét; API tính lại tuổi dữ liệu khi đọc, không giữ nhãn “mới” vô hạn.
5. Khi worker nhận quote, dashboard hiển thị p50/p95/p99 event-to-commit, phiên ghi và số bước.
   Không có mẫu đo thì báo chưa có dữ liệu. Heartbeat quá 10 giây được đánh dấu cũ.

Shadow observations dùng lại TA đã tính, không gọi thêm API trong đường xử lý quote,
không thay đổi tín hiệu, khối lượng hoặc tài khoản. Chỉ giữ snapshot mới nhất tối đa 20 coin;
chưa dùng dữ liệu này để huấn luyện. API đọc: `GET /api/market_observations`.

## Ghi phiên để replay

Chỉnh `.env`, rồi khởi động lại dashboard **hoặc** scanner:

```dotenv
TRADING_MODE=SCALP_ONLY
LIVE_PRICES_ENABLED=true
EXECUTION_TAPE_ENABLED=true
EXECUTION_TAPE_MAX_MB=512
```

Không chạy nhiều worker thực thi trên cùng database trong phiên ghi. Không sửa vốn,
chạy xử lý nến/repair hoặc thay cấu hình giữa phiên. Các tác động ngoài recorder có thể
làm replay báo khác biệt. Nếu database có setup swing đang hoạt động, recorder từ chối
khởi tạo và chặn entry mới; quản lý thoát vị thế vẫn chạy.

Mỗi phiên tạo `seed.db`, `manifest.json`, `events.jsonl` trong `execution_tapes/` cạnh
database (hoặc thư mục `EXECUTION_TAPE_DIR`). Manifest lưu phiên bản, cấu hình và hash
checkpoint; JSONL lưu thời điểm matcher, bid/ask, setup mới và digest sổ lệnh/tài khoản.
Các record có chuỗi SHA-256 để phát hiện hỏng file/sửa ngoài ý muốn, không phải chữ ký
chống người có quyền viết lại toàn bộ phiên.

Tắt ứng dụng đúng quy trình để có footer kết thúc. Chạy:

```bash
python -m learning.execution.execution_tape --session data/execution_tapes/<ten-phien> --database data/replay-alpha23.db
```

Thay đường dẫn bằng thư mục thực tế; output database phải chưa tồn tại.
`verified: true` nghĩa các input đã ghi tái tạo cùng trạng thái kinh tế và lifecycle;
không có nghĩa chiến lược có lời hay đã thu đủ dữ liệu của sàn.
Exit code: `0` khớp, `1` lệch sổ lệnh, `2` phiên hỏng/thiếu hoặc tham số không hợp lệ.
Replay không sửa database gốc. Có thể chạy lại với tên output khác để đối chiếu.

Recorder ghi **quote hợp lệ được đưa đến paper matcher**, không phải toàn bộ tick sàn,
order-book depth hoặc các gói bị loại trước matcher. Ngắt kết nối vẫn tạo khoảng trống
dữ liệu. Thiếu footer sau crash sẽ bị từ chối chứng nhận; phục hồi crash là bước sau.

Ghi file và `fsync` đồng bộ tăng độ trễ, nên mặc định tắt. Đo p95/p99 trên VPS với chế độ
ghi thực tế trước khi đặt mục tiêu tốc độ. Đợt này chưa cam kết mức latency tuyệt đối.
Hết dung lượng hoặc ghi thất bại sẽ chặn entry mới nhưng vẫn xử lý thoát lệnh;
phiên lỗi không được chứng nhận replay. Giới hạn 512 MiB tính **mỗi phiên**, bao gồm
checkpoint; cần tự lưu trữ/xóa phiên cũ khi ứng dụng đã dừng. Chưa có retention toàn thư mục.

## Lỗi logic được chỉnh

- Timestamp thiếu, quá cũ hoặc ở tương lai không được báo là dữ liệu mới.
- Tuổi snapshot bằng 0 được giữ đúng, không biến thành `null`.
- Thiếu funding/taker/OI không hiển thị các giá trị trung lập giả.
- Giả thuyết covering/unwinding cần biến động giá và OI cùng cửa sổ 24h;
  giá nằm trên EMA không đủ để suy luận giá tăng trong cửa sổ OI.
- OI change cửa sổ ngắn từ collector hiện tại không bị gán nhãn 24h trong tích hợp mới.

## Nâng cấp tiếp theo, theo thứ tự

1. Thu forward 2–4 tuần, kiểm tra lệch replay, phí, spread, số lần mất kết nối và p95/p99.
2. Thu derivative/taker bằng worker riêng với timestamp, đơn vị, cửa sổ và chất lượng
   từng nguồn; thêm lịch sử có retention, đồng bộ biến động giá/OI trước khi phân loại.
3. So sánh chiến lược theo regime, holdout và net expectancy sau phí; kiểm soát chọn quá
   nhiều giả thuyết. Mô hình mới phải vượt challenger/champion ngoài mẫu.
4. Tách learner chạy hằng ngày khỏi đường thực thi; chỉ cập nhật đề xuất, có rollback
   và phê duyệt trước khi dùng trong giao dịch. Bot chưa “tự học tốt hơn mỗi ngày” ở bản này.
5. Tối ưu I/O sau profiling; làm PWA/Windows client sau khi engine và dữ liệu đủ ổn định.
   APK native chưa phải ưu tiên.

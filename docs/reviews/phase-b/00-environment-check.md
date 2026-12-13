# Giai đoạn B · 00 · Kiểm tra môi trường

Kết luận: **không đạt**. Môi trường cloud của Agent 1 không lấy được dữ liệu Binance USD-M và
không giữ được tiến trình 24 đến 72 giờ. Chưa chạy paper trading, chưa có tiến trình nào đang
chạy cho giai đoạn B.

- Ngày kiểm tra: 13/12/2026, 19:21 đến 19:25 giờ Việt Nam.
- Main: `1bdba29` (sau `fb21e5d`, thêm #179: tài liệu nghiệm thu A.1 của Agent 2, không đổi code).
- Lệnh: `python deploy/phase-b/check_env.py --ws-seconds 10`, cùng ba bộ nghiệm thu.

| Mục | Kết quả |
|---|---|
| Hệ điều hành, Python | Ubuntu 24.04.5, Linux 6.18 x86_64, Python 3.13.18 |
| Thư viện | ccxt 4.5.97, aiohttp 3.14.5, pandas 2.2.3, numpy 2.2.6, SQLite 3.45.1 |
| CPU, RAM, ổ đĩa | 4 lõi, 15,7 GiB, còn 55,6 GiB |
| DNS | `fapi.binance.com` phân giải được; `fstream.binance.com` không phân giải được |
| HTTPS Binance Futures | `/fapi/v1/time` và `/fapi/v1/exchangeInfo` trả **HTTP 451**: sàn từ chối theo vị trí của máy |
| WebSocket USD-M | không kết nối được (`ClientConnectorDNSError`), 0 báo giá |
| Đồng bộ thời gian với sàn | không đo được vì không đọc được giờ sàn |
| Xác nhận hợp đồng USD-M perpetual | không xác nhận được |
| SQLite ghi, đọc, sao lưu, khôi phục | đạt: 1 000 dòng, `integrity_check` ok |
| Duy trì tiến trình khi đóng phiên | không đạt: máy bị thu hồi khi không hoạt động, tiến trình nền dừng vài phút sau khi phiên nghỉ; không có systemd |
| Tiến trình scanner đang chạy | không có |
| `tests.a2_a1_acceptance` | 13/13 đạt |
| `tests.a2_phase_a_audit` | 112/112 đạt |
| `tests.a2_money_audit` | 65/65 đạt |

Nguyên nhân gốc: mạng đi ra của môi trường cloud nằm ở vị trí Binance không phục vụ (HTTP 451),
và máy chủ luồng `fstream` không được phép trong mạng của phiên. Lỗi DNS mà Agent 2 gặp có cùng
biểu hiện trong công cụ thu (`ClientConnectorDNSError`). Đây không phải lỗi của mã. Không thử
đi vòng qua proxy, bản sao hay nguồn khác.

Việc cần để chạy tiếp: một máy ở vị trí Binance cho phép, luôn bật 72 giờ (VPS Linux có
systemd, hoặc máy Windows). Bộ lệnh và thứ tự chạy ở `deploy/phase-b/README.md`; bước đầu tiên
trên máy đó là chạy lại `check_env.py` và chỉ đi tiếp khi mã thoát là 0.

## Kiểm tra độc lập trên máy Dot · 13/12/2026, 19:38–19:41 ICT

Kết luận: **không đạt trên môi trường Dot**. Kết quả REST lần này khác lần thử phía trên; WebSocket vẫn không có báo giá. Không mở phiên paper.

- SHA: [`68927989f97e8dda35ceea6bc78e8dc81c8a799d`](https://github.com/hhhhlalal/crypto-scanner-v4/commit/68927989f97e8dda35ceea6bc78e8dc81c8a799d). So với `fb21e5d`: #179 tài liệu; #180 bộ lệnh, tài liệu và kiểm thử giai đoạn B. Không đổi engine/thuật toán trong hai PR.
- Debian 13 x86_64, Linux 6.18.64, Python 3.12.16, CCXT 4.5.97, aiohttp 3.14.5, NumPy 2.2.6, pandas 2.2.3, SQLite 3.53.1. `pip check` không có phụ thuộc hỏng. Máy thấy 9 CPU logic, RAM 9,7 GiB và ổ còn 59,2 GiB ở lúc đo.
- DNS của tiến trình Python báo `Temporary failure in name resolution` cho cả `fapi.binance.com` và `fstream.binance.com`. HTTPS qua đường ra HTTPS có sẵn của máy trả 200 cho `/fapi/v1/time` và `/fapi/v1/exchangeInfo`. Metadata REST báo cả BTCUSDT và ETHUSDT là `PERPETUAL / USDT / TRADING`, có `PRICE_FILTER`, `LOT_SIZE` và `MIN_NOTIONAL`. Đây không xác nhận rule hiện hành có thể dùng trong cohort.
- Độ lệch theo phép đo điểm giữa của preflight: −1.999 ms với RTT 4.109 ms, vượt mức 1.000 ms; RTT lớn nên không kết luận đồng hồ máy thực sự lệch 1.999 ms. Chưa xác nhận đồng bộ với sàn.
- WebSocket USD-M của công cụ hiện có: `ClientConnectorDNSError`; BTC 0, ETH 0. Không cấu hình lại tuyến mạng.
- SQLite WAL: ghi, đọc và sao lưu/khôi phục 1.000 dòng; `integrity_check` trả `ok`. Đây là probe SQLite, chưa phải restart một phiên paper có vị thế.
- Không có scanner thực qua kiểm tra độc lập và lần gọi checker riêng. Một lần gọi từ shell gộp bắt nhầm lệnh cha chứa chữ `python` và `portfolio_research`; không tính đây là scanner đang chạy. Trên máy đích phải đối chiếu PID và câu lệnh chính xác, không bỏ qua tiến trình thật.
- Không có systemd đang chạy. Probe tiến trình tách phiên đã ghi dòng bắt đầu nhưng chưa ghi mốc 12 giây khi gọi lại sau khi lệnh kết thúc. Không có bằng chứng chạy nền 24–72 giờ. Không triển khai service.
- Ba kiểm toán bắt buộc: `a2_a1_acceptance` 13/13, `a2_phase_a_audit` 112/112, `a2_money_audit` 65/65. Cả ba mã thoát 0. `tests/test_a1_phase_b_kit.py`: 4 đạt. Không suy rộng thành nghiệm thu paper bằng dữ liệu thị trường.

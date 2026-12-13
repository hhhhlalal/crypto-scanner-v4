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

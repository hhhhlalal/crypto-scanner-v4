# Giai đoạn B · 01 · Kiểm tra luồng dữ liệu

Kết luận: **không đạt, dừng ở lô thử**. Không có báo giá thực tế nào, nên chưa chạy lượt thu 60
phút và chưa có số đo độ trễ, tỷ lệ thiếu, kết nối lại hay dung lượng.

Chạy trên môi trường cloud của Agent 1, main `1bdba29`, ngày 13/12/2026 (giờ Việt Nam):

| Lô | Lệnh | Báo giá | Trạng thái | Lý do chặn chính |
|---|---|---|---|---|
| `preflight-001`, 19:22 | `portfolio_research capture` 60 giây | 0 | quarantine | `ClientConnectorDNSError`, `no_book_quotes`, `missing_observation` cho cả hai mã |
| `hour-cloud-001` lô 1, 19:25 | `deploy/phase-b/capture_hour.py`, 30 giây | 0 | quarantine | như trên, thêm `recorded_gap` |
| `hour-cloud-001` lô 2 | như trên | 0 | quarantine | như trên |

Mã được đăng ký đúng hợp đồng: `requested_symbols` BTC/USDT, ETH/USDT; `ccxt_symbols`
BTC/USDT:USDT, ETH/USDT:USDT. Công cụ thu thoát mã 0 dù không có báo giá; `capture_quality`
trả mã 1 và trạng thái quarantine như thiết kế. Không có dữ liệu giả, không ghép lô.
Nguyên nhân gốc ở `00-environment-check.md`. Dữ liệu các lô này nằm ngoài repo.

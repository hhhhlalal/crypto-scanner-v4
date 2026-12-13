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

## Lô kiểm tra độc lập trên máy Dot · 13/12/2026, 19:40:11 ICT

Tại SHA [`68927989f97e8dda35ceea6bc78e8dc81c8a799d`](https://github.com/hhhhlalal/crypto-scanner-v4/commit/68927989f97e8dda35ceea6bc78e8dc81c8a799d), chạy lệnh capture 60 giây bằng một thư mục mới cho BTC/USDT, ETH/USDT. Luồng lỗi DNS và trả sớm; không đủ 60 giây dữ liệu. Lệnh capture trả 0, nhưng `ops.capture_quality` trả **1 / quarantine**.

| Chỉ số | BTC/USDT | ETH/USDT |
|---|---:|---:|
| Báo giá hợp lệ | 0 | 0 |
| Quan sát | 0 | 0 |
| Báo giá sau quan sát | 0 | 0 |

Lý do chặn: `ClientConnectorDNSError`, `incomplete_capture`, `recorded_gap`, thiếu tập ứng viên và quan sát, không có báo giá. Không dùng dữ liệu thay thế. `eligible_for_economic_evidence=false`, `funding_settlement_coverage=not_claimed`, `paper_capital_changed=false`.

Mã băm đối chiếu lô:

- Dataset: `2dd558ee080beaad3d3ecda5f4d793e6390484ead71bd41180bf8193507c932c`
- Cohort: `15c1ae55e7289144203616689c5e1c553cd405bbec97707dbb20d2035aeceecf`

Không có số đo độ trễ nhận, tỷ lệ thiếu, reconnect, funding, mark hay spread. Không chạy 60 phút; không mở tài khoản, không có PID service hay database paper của Giai đoạn B. Giữ bằng chứng thô ngoài Git. Chỉ đặt mốc 60 phút, 6 giờ, 24 giờ và 72 giờ sau khi bắt đầu lượt đo tương ứng trên máy đạt.

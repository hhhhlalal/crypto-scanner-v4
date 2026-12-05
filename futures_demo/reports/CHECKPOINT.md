# Checkpoint 2026-12-05 — đo khớp, chưa chấp nhận sửa chiến lược

Nền: `demo/binance-futures-preview`, commit
`201b9b81762976bcb8c3b622510205920aab7322`. Không sửa main, không PR,
không lịch định kỳ, không gửi lệnh ký hay lệnh vào bộ khớp.

## Thứ tự và ma trận thay đổi

| Vòng | Thay đổi | Dataset / cách dùng | Kết quả | Quyết định |
|---|---|---|---|---|
| 0 | Baseline giữ nguyên | CSV 10 lệnh đã có, SHA-256 trong JSON; chỉ chẩn đoán | 6 dương / 4 âm; +0.93294568 USDT; DD đã chốt 1.88563831%; ba cuối -0.76947194 USDT | Không đạt mục tiêu 9/10; không dùng lại để chọn ngưỡng |
| 1 | Đo timestamp/bid-ask/RTT, sizing và sổ khớp; không đổi tín hiệu/exit | Test cơ chế synthetic + public Demo snapshot mới, tách khỏi ledger cũ | 35 tests xanh; quote BTC và 3 ETH đọc được; 0 setup/0 lệnh đóng trong recording công khai | Giữ công cụ đo; chưa chứng minh khớp hay lợi nhuận tốt hơn |
| Đối chứng chuẩn bị | Duy nhất net RR tới TP1 >= 1.0 sau chi phí, default OFF | `mechanics.jsonl` chỉ kiểm tra tính toán; chưa có holdout chiến lược mới | CLI chạy baseline/filter ở 2/5 bps; không dùng số synthetic để quyết định | Chưa adopt; chờ dataset độc lập, không thử ngưỡng khác |

Không có vòng tối ưu lại trên 10 lệnh; không nới confirmation, không tăng đòn bẩy,
không đổi exit thời gian. Chưa có cơ sở chọn bản chiến lược mới thay bản nền.

## Chẩn đoán 10 lệnh theo thời gian

`baseline_10_diagnostic.json` có từng ET mô phỏng, SL gốc, target TP1 đã ghi,
trạng thái thoát và tách gross/trading cost/funding/net. Đây là **phân tích lại ledger
mô phỏng đã có, không phải chạy lại toàn bot hoặc 10 fill sàn mới**. Bot baseline
không tái dựng được chỉ từ CSV tổng hợp; thiếu source dataset toàn bộ setup/nến/quote.

| Chỉ tiêu | Quan sát | Mục tiêu thử nghiệm |
|---|---:|---:|
| Lệnh net dương | 6/10 | >=9/10 |
| Lệnh net âm do SL | 1 | <=1 |
| Trạng thái terminal TP1 trong ledger | 3 | >=5 lần TP, cần xác minh phân loại |
| Partial rồi BE theo trạng thái | 1 | >=2 |
| Thoát thời gian lỗ | 3 | Chỉ chẩn đoán; không đổi quy tắc |
| Hết horizon sau partial | 2 | Không gắn nhãn TP cuối |

Không đếm partial thành một lệnh thắng riêng. Ledger không chứa giá/qty/time
của từng partial, TP cuối hoặc giá fill còn lại tại BE; vì vậy chỉ xác nhận được
nhãn trạng thái, không tự suy diễn giá BE=ET đã quan sát. Một lệnh SL có net
-1.00122977 USDT; ngân sách dự kiến không bảo đảm lỗ thực/giả lập <=1 USDT.
Không có sizing/tick/lot gốc nên chưa xác minh lại giới hạn rủi ro dự kiến của
ledger cũ. Notional ghi trong mẫu <=100 và thời gian fill-close không chồng lấn.

Số setup không khớp, fill rate và net/setup của riêng CSV này **chưa biết**, vì nó
chỉ có lệnh đã đóng. Các số nền 19/227 hay 23/227 thuộc so sánh khác được truyền
lại, không ghép vào mẫu 10 để làm mẫu số. +0.51% ở stress 5 bps trước đây là số
tham chiếu được cung cấp, không phải kết quả đã tái lập trong checkpoint này.

## Lệnh đã chạy và bằng chứng

```bash
python -m unittest discover -s futures_demo/tests -v
python -m compileall -q futures_demo
python -m futures_demo.baseline_report --ledger futures_demo/reports/baseline_10_reference.csv
python -m futures_demo.binance_preview --fixture --symbol BTCUSDT
python -m futures_demo.execution_study capture --symbol ETHUSDT --samples 3 --output futures_demo/reports/public_demo_quotes.jsonl
python -m futures_demo.execution_study replay --events futures_demo/reports/public_demo_quotes.jsonl
python -m futures_demo.execution_study compare --events futures_demo/examples/mechanics.jsonl
```

Smoke BTC: preview fixture dùng public Demo thật, quantity 0.0012, notional
53.137560 USDT, estimated stop loss 0.9370383120 USDT; **không gửi** payload.
RTT BTC 9848.78 ms, event age 142 ms. Ba ETH: RTT 6923.42–8447.79 ms,
event age 577–1677 ms. Chưa đủ mẫu đánh giá ổn định; không coi là fill latency.
Quote, bid/ask/depth và timestamp gốc trong JSON/JSONL kèm theo.

35 tests xanh trên Python 3.12.16; log đầy đủ tại `test_results.txt`.
Tests chỉ kiểm chứng cơ chế: midpoint hai chiều, không đọc nến tương lai,
opening quote, quote stale/future/duplicate, một active BTC/ETH, không DCA,
lot/tick/risk/minimum, phí/funding/partial, drawdown quan sát, import fill,
dedupe, lỗi funding đến trễ và CLI thực tế với dữ liệu synthetic. HTTP tests
mock socket để chứng minh production/order/batchOrders/order-test POST bị chặn
trước network; redirect bị chặn. Không thử gửi lệnh production để kiểm chứng.

Chưa chạy full suite scanner/CI trên Windows hoặc Python 3.10/3.13. Workspace
ban đầu chỉ có module Demo; Git CLI không có auth, dùng connector GitHub cho
đọc/publish, không cài credentials vào Git. CI hiện chỉ trigger main/PR; không mở
PR và không thay workflow. `learning/trade_lifecycle.py` gốc được stage để test,
không đưa thay đổi module đó lên nhánh.

## Điểm dừng và bước còn thiếu

1. Cần dataset baseline tái lập và cửa sổ mới chưa dùng: tất cả setup kể cả không
   khớp, plan/nến confirmation tại thời điểm đó, opening bid/ask nhận sau tín hiệu,
   rules/sizing, exit partial/BE/TP/time của đúng entry, settlement funding. Chỉ
   CSV kết quả tổng hợp không đủ. Recorder mới chưa tự nối scanner/lifecycle.
2. Chưa có Demo credentials được cấp an toàn; không gọi signed endpoint. Partial
   fill/giá khớp sàn chỉ test bằng báo cáo mock; capture public không có fill sàn.
3. Chạy cùng cửa sổ mới theo thời gian, chấm net/setup gồm unfilled, fill rate,
   drawdown; chỉ xem xét giữ filter nếu tốt hơn baseline và rủi ro vẫn đạt.
   Kiểm chứng tiếp bằng cửa sổ khác; ghi số thật nếu dưới 30–50 đóng. Hiện mới
   10 đóng chẩn đoán cũ, **0 đóng độc lập mới**, nên chưa có quyết định lợi nhuận.

10 mẫu ít và đã dùng chẩn đoán, không chứng minh đạt mục tiêu hoặc tổng quát hóa.
Không yêu cầu Thái mở máy tính; chỉ cần dữ liệu/nguồn truy cập và phương thức cấp
bí mật Demo an toàn khi sang bước kiểm chứng tài khoản. Không gửi khóa qua chat.

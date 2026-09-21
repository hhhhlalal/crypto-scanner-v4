# Changelog v4.0.0-alpha.6 — Economic Shadow Learning

## Mục tiêu

Mốc này học chất lượng kinh tế của **setup đã được chiến lược hiện tại tạo
ra**, thay vì tiếp tục ép model hướng `P(up)` làm cả ba nhiệm vụ dự đoán hướng,
khả năng khớp và lợi nhuận. Hệ thống vẫn là **PAPER / READ-ONLY**; không có
code đặt, sửa hoặc hủy lệnh thật.

## 1. Target hai tầng

- Head 1: `P(fill before expiry)` trên mọi outcome terminal, bao gồm setup hết
  hạn không khớp.
- Head 2: `P(net-R > 0 | filled)` chỉ trên outcome đã fill.
- Expected net-R kết hợp hai xác suất với average win/loss R chỉ lấy từ tập
  train. No-fill có utility bằng 0 và không bị giả định chịu phí giao dịch.

`target_version`, `strategy_version`, `plan_policy_version`, feature order và
feature schema hash đều nằm trong metadata. Predictor từ chối model sai vai
trò hoặc sai schema để tránh nạp nhầm model direction.

## 2. Point-in-time và chống leakage

Economic features chỉ gồm dữ liệu đã biết khi setup được phát hiện: technical
features gốc, side, hình học Entry/SL/TP, score, funding/basis, snapshot
spread/depth/imbalance và độ bền của visible wall. Outcome, actual fill,
MFE/MAE, PnL tương lai và fill-audit sau xác nhận không được làm feature.

Split theo thời gian có purge bằng `outcome_time_ms`: mẫu train/calibration có
outcome chồng sang cửa sổ kế tiếp bị loại. Calibration Platt được fit riêng
cho từng head.

## 3. Promotion chỉ vào shadow

Candidate phải vượt đồng thời:

- AUC và Brier của cả fill head lẫn profit head;
- số setup được chọn, coverage tối thiểu/tối đa;
- average utility-R và profit factor ngoài mẫu;
- không kém active shadow incumbent về utility và profit factor.

Ngay cả khi promote, model chỉ chú thích `P(fill)`, `P(lãi | fill)` và expected
net-R. Invariant được test tự động: `actionable` và `setup_grade` không được
thay đổi; model không lọc, rerank, sửa kế hoạch hay cấp vốn.

## 4. Forward validation

Dự đoán shadow được chụp vào `paper_trades` cùng setup. Khi lifecycle kết thúc,
`economic-status` so sánh dự đoán cũ với outcome paper thật: coverage,
calibration gap của fill/profit và khoảng cách expected-R so với realized-R.
Nhờ vậy lần retrain sau dùng được dữ liệu mới mà không ghi đè lịch sử dự đoán.

## 5. Fill execution audit hậu xác nhận

Sau khi nến đóng xác nhận entry, scanner lấy một order-book snapshot nhẹ cho
vị thế vừa mở và lưu:

- độ trễ từ fill-time logic tới thời điểm quan sát;
- best bid/ask, spread, depth, imbalance;
- kết quả execution simulator trên requested notional của paper account.

Đây là proxy hậu xác nhận, không phải order book lịch sử đúng thời điểm trong
nến. Audit không gọi settlement, không sửa actual entry/PnL và không dùng làm
feature signal-time. Nếu snapshot không lấy được, tracker retry có giới hạn và
ghi rõ trạng thái missed thay vì giả số liệu.

## 6. Lệnh vận hành

```powershell
python learning_cli.py --version
python learning_cli.py economic-status
python learning_cli.py train-economic
python learning_cli.py backtest-economic
python -m unittest discover -s tests -v
python main.py --once
python training_app.py
```

Không cần xóa `data/learning.db`; migration là idempotent. Nên sao lưu database
trước lần chạy đầu. Không dùng `--force` cho đánh giá thường ngày vì tùy chọn
đó chỉ phục vụ smoke-test dataset nhỏ; nó không bỏ qua các promotion gate.

Chuỗi phiên bản đúng:

```text
Crypto Scanner 4.0.0-alpha.6-economic-shadow
```

## 7. Giới hạn còn chủ ý giữ lại

- Active economic model vẫn chưa có quyền can thiệp quyết định. Chỉ cân nhắc
  chuyển từ shadow sang gate sau khi có đủ forward outcomes ở regime mới.
- Fill audit REST không mô phỏng queue position hoặc tick path trong nến.
- Hai head dùng holdout purge cố định; walk-forward nhiều fold cho economic
  target là mốc kiểm định tiếp theo nếu forward sample đủ lớn.
- On-chain/ETF flow chưa được thêm; ưu tiên hiện tại vẫn là đo đúng lifecycle,
  execution và utility của chính setup bot tạo ra.

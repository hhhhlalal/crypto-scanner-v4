# Changelog v4.0.0-alpha.5 — Truth & Execution Integrity

## Mục tiêu

Mốc này không cố tạo thêm nhiều tín hiệu. Nó sửa các trường hợp paper report
có thể đẹp hoặc xấu sai vì thiếu dữ liệu, khối lượng không hợp lệ theo quy tắc
sàn, thanh khoản giả từ một snapshot, hoặc sizing nhìn sai equity.

Hệ thống vẫn là **PAPER / READ-ONLY**: không có code đặt, sửa hay hủy lệnh thật.

## 1. DATA GAP có thể phục hồi

- Thiếu một nến không còn biến trade thành kết quả cuối `DATA_GAP`.
- Trade chuyển sang `DATA_REPAIR_PENDING`, giữ nguyên trạng thái đã fill/chưa
  fill và được thử lại khi dữ liệu được backfill.
- Dashboard hiển thị timestamp thiếu, số lần sửa và tách riêng setup/vị thế
  đang chờ sửa dữ liệu.
- Migration tự mở lại position từng bị void chỉ vì `DATA_GAP`; balance cũ không
  bị cộng/trừ lại.

## 2. Execution audit theo quy tắc sàn

- Snapshot setup lưu best bid/ask, spread, depth hai phía, imbalance, thời điểm
  quan sát và exchange filters.
- Paper sizing làm tròn theo `stepSize`/contract size và kiểm tra min/max
  quantity, min/max notional.
- Notional bị giới hạn theo phần trăm visible depth; kết quả có thể là
  `FILLED`, `PARTIAL` hoặc `REJECTED`.
- Setup bị sàn giả định từ chối vẫn đi hết tracker lifecycle để giữ dữ liệu
  outcome; chỉ paper account không cấp vốn.
- Slippage cost dùng mức lớn hơn giữa cấu hình nền và nửa spread quan sát tại
  signal. Đây vẫn là mô phỏng bảo thủ, không phải fill tick-by-tick thực tế.

## 3. Thanh khoản phải bền vững

- Visible order-book wall được lưu thành chuỗi snapshot.
- Một wall đơn lẻ chỉ tăng metadata/điểm yếu và không được dịch Entry hoặc TP.
- Chỉ wall cùng phía xuất hiện đủ số lần trong vùng tolerance và cửa sổ thời
  gian cho phép mới được dùng để điều chỉnh giá kế hoạch.
- UI và dữ liệu gọi đúng là `visible-depth wall`, không suy diễn thành
  liquidation heatmap.

## 4. Risk-equity và circuit breakers

- Sizing mới dùng `min(realized balance, point-in-time equity)`: lỗ chưa chốt
  làm giảm size lệnh kế tiếp; lãi chưa chốt không được dùng để phóng đại risk.
- Equity tại thời điểm fill chỉ đọc nến đã đóng trước thời điểm đó.
- Circuit breaker mặc định chặn cấp vốn mới khi chạm một trong ba ngưỡng:
  lỗ đã chốt trong ngày 3%, drawdown equity 10%, hoặc 4 lệnh thua liên tiếp.
- Tracker tiếp tục quan sát setup bị chặn để dataset không bị selection bias.

## 5. Cấu hình mới

```dotenv
LIQUIDITY_PERSISTENCE_MIN_OBSERVATIONS=3
LIQUIDITY_PERSISTENCE_TOLERANCE_BPS=35
LIQUIDITY_PERSISTENCE_MAX_AGE_SECONDS=600
LIQUIDITY_PERSISTENT_WALL_PRICE_ADJUSTMENT=true

PAPER_ACCOUNT_MAX_DEPTH_PARTICIPATION_PCT=1
PAPER_ACCOUNT_CIRCUIT_BREAKERS_ENABLED=true
PAPER_ACCOUNT_MAX_DAILY_LOSS_PCT=3
PAPER_ACCOUNT_MAX_DRAWDOWN_PCT=10
PAPER_ACCOUNT_MAX_CONSECUTIVE_LOSSES=4
```

## 6. Nâng cấp và kiểm tra

Không xóa `data/learning.db`. Schema được migration tự động và idempotent.
Nên sao lưu trước lần chạy đầu:

```powershell
Copy-Item .\data\learning.db .\data\learning.alpha4.backup.db
python learning_cli.py --version
python -m unittest discover -s tests -v
python main.py --once
python training_app.py
```

Chuỗi phiên bản đúng là:

```text
Crypto Scanner 4.0.0-alpha.5-truth-execution
```

### Tương thích Windows

Connection SQLite nay được đóng tường minh sau mọi transaction. Context
manager mặc định của `sqlite3.Connection` chỉ commit/rollback chứ không đóng
file handle; Linux có thể che lỗi này, còn Windows báo `WinError 32` khi bộ
test xóa database tạm. Test regression và CI Windows/Python 3.13 đã được thêm
để chặn lỗi quay lại.

## 7. Giới hạn còn chủ ý giữ lại

- Execution snapshot hiện lấy tại lúc phát hiện setup, chưa phải order book tại
  đúng thời điểm nến xác nhận fill.
- Partial fill là ước lượng theo depth cap, chưa mô phỏng queue position hay
  market impact nhiều tầng giá.
- Mốc này chưa thay target/label của base direction model. Việc đó cần một
  migration dataset và benchmark ngoài mẫu riêng sau khi alpha.5 có dữ liệu
  paper đủ sạch.

# Dữ liệu, học máy và kiểm định giao dịch mô phỏng

[Mục lục](../README.md) · [Cài đặt](START.md) · [Tín hiệu](SIGNALS.md) · [Học và kiểm định](LEARNING.md)

## 11. Dataset, training và backtest

### 11.1. Scanner tự thu thập gì?

Khi `LEARNING_ENABLED=true`, mỗi chu kỳ scanner tự động ghi dữ liệu:

1. Chỉ lưu các **nến đã đóng** vào `data/learning.db`; nến đang chạy bị
   loại khỏi indicator để tránh repaint.
2. Lưu vector feature đúng như model nhìn thấy tại thời điểm đó. Mỗi mốc
   thời gian chỉ có một bản ghi nên chạy scanner 60 giây/lần không nhân bản
   cùng một sample.
3. Chụp feature mỗi 4 nến 15m (mỗi giờ), nhưng đọc đường đi bằng nến 15m;
   sau đủ 48 nến (= 12 giờ), hệ thống gắn nhãn triple-barrier và outcome
   vùng retest mà không bỏ lỡ biến động nằm giữa hai nến 1h.
4. Lưu snapshot funding/basis point-in-time và các settlement funding thật;
   dữ liệu tương lai chỉ dùng tính PnL, không rò vào feature ra quyết định.
5. Ghi rõ `TP1`, `SL`, `NO_FILL_EXPIRED`, `OPEN_EXPIRED`; nếu cùng một nến
   chạm cả TP và SL thì tính `SL_CONSERVATIVE`.

Training/backtest nặng không còn được thử ở mọi vòng quét. `main.py` chỉ claim
một slot UTC mỗi ngày (mặc định `00:15 UTC`) qua SQLite, nên restart hoặc mở
nhiều process không làm train trùng. Job vẫn tôn trọng số sample tối thiểu,
số ngày dữ liệu, số nhãn mới, cooldown và toàn bộ promotion gate.

SQLite chạy local và không cần API trả phí. `data/` bị git-ignore để DB lớn
hoặc dữ liệu cá nhân không bị đóng gói/commit ngoài ý muốn.

### 11.2. Backfill dữ liệu lịch sử

Ví dụ tải BTC và ETH Futures từ đầu năm 2025:

```bash
python learning_cli.py collect \
  --symbols BTC/USDT,ETH/USDT \
  --timeframes 15m,1h,4h,1d \
  --since 2025-01-01
```

Khuyến nghị cho training đa coin: tự chọn **15 coin mới có quote volume 24h
cao nhất**, bỏ những coin đã phủ đủ dữ liệu trong SQLite:

```powershell
python learning_cli.py collect --top-liquid 15 --new-only --timeframes "15m,1h,4h,1d" --since "2025-01-01"
```

`--top-liquid` lấy thứ hạng trực tiếp từ sàn tại lúc chạy, ưu tiên perpetual
USDT Futures, loại stablecoin/token đòn bẩy và chỉ giữ một contract cho mỗi
base coin. `--new-only` giúp BTC/ETH/SOL đã có đủ range không bị tải lại.
Danh sách coin thực tế được in ra trước khi backfill để người dùng audit.
Lệnh `collect` mặc định tải thêm lịch sử funding cho từng coin. Nếu OHLCV đã
có sẵn như database hiện tại, chỉ bổ sung funding mà không tải lại nến:

```powershell
python learning_cli.py collect-funding --top-liquid 50 --since "2025-01-01"
```

Có thể kết hợp danh sách cố định và danh sách động, hoặc loại coin không muốn:

```powershell
python learning_cli.py collect --symbols "AAVE/USDT,LINK/USDT" --top-liquid 10 --new-only --exclude-symbols "DOGE/USDT" --timeframes "15m,1h,4h,1d" --since "2025-01-01"
```

Sau đó tái tạo feature theo đúng thời điểm lịch sử. `stride=4` nghĩa là lấy
một sample sau mỗi 4 nến 15m (= mỗi giờ), giúp bootstrap nhanh hơn:

```bash
python learning_cli.py bootstrap --stride 4
python learning_cli.py resolve
```

Khi số coin lớn, có thể giới hạn 2.000 sample gần nhất mỗi coin trong lượt
đầu để giảm thời gian CPU nhưng vẫn giữ khoảng 83 ngày dữ liệu/coin:

```powershell
python learning_cli.py bootstrap --stride 4 --max-samples 2000
```

Để có đủ EMA200 trên khung 1D, mốc `--since` nên cách hiện tại ít nhất khoảng
210 ngày. Thu thập dài hơn sẽ giúp walk-forward đi qua nhiều trạng thái thị
trường hơn.

### 11.3. Training và model promotion

```bash
python learning_cli.py train
python learning_cli.py backtest
python learning_cli.py status
```

Trainer không random-shuffle dữ liệu. Nó chia theo thời gian và đặt một
**purge gap** bằng đúng label horizon để future bars của tập train không rò
sang tập test. LightGBM probability được Platt-calibrate trước khi đánh giá.

Candidate chỉ trở thành `models/lgbm_trend_predictor.txt` khi đồng thời:

- AUC và Brier đạt ngưỡng cấu hình;
- expectancy ngoài mẫu dương sau fee, slippage và funding;
- có đủ số lệnh ngoài mẫu;
- nếu đã có incumbent, candidate phải tốt hơn về AUC, không tệ hơn về
  calibration, expectancy và drawdown.

Backtest active model chỉ dùng phần dữ liệu từ ranh giới test ngoài mẫu trở
đi. Các coin phát tín hiệu cùng một timestamp được gộp thành một kỳ danh mục
khi tính equity/drawdown, không bị giả định thành nhiều lệnh nối tiếp. Return
triple-barrier và thời gian giữ thực tế được dùng để trừ fee, slippage và
**tổng funding settlement có dấu thực tế** trong khoảng giữ lệnh. LONG/SHORT
được cộng/trừ ngược dấu; lệnh thoát trước countdown chịu 0 funding. Sample cũ
chưa có coverage funding mới dùng `BACKTEST_FUNDING_BPS_PER_8H` làm fallback
bảo thủ. Không lấy close cuối horizon nếu lệnh đã chạm barrier sớm.

Trong `LEARNING_MODE=live`, auto-promotion luôn bị khóa. Chế độ mặc định là
`paper`; model ML chỉ chiếm 20% Total Score, còn volume-first rule engine vẫn
giữ 80% quyền quyết định.

Để test kỹ thuật pipeline khi chưa đủ 500 mẫu:

```bash
python learning_cli.py train --force --candidate-only
```

Lệnh này cho phép train từ 80 mẫu nhưng không đưa candidate vào scanner.
Không nên dùng model thử đó làm bằng chứng chiến lược có lợi nhuận.

### 11.4. Nhịp tự học mặc định

- ít nhất 500 nhãn và tối thiểu 30 ngày dữ liệu mới có thể tạo model đầu tiên;
- sau đó cần thêm ít nhất 100 nhãn;
- tối đa một lần retrain mỗi 24 giờ;
- model không đạt promotion gate vẫn được giữ trong `models/candidates/`
  để audit, nhưng không ảnh hưởng tín hiệu đang chạy.

Mẫu có nến tương lai bị đứt quãng được đánh dấu `INVALID_DATA_GAP` và loại
khỏi training. Mỗi `STRATEGY_VERSION` có dataset/cadence riêng, nên thay đổi
logic feature không làm model mới học lẫn nhãn của phiên bản cũ.

Toàn bộ ngưỡng có thể chỉnh trong `.env`. Khi chưa có đủ dữ liệu hoặc chưa
cài LightGBM, scanner vẫn chạy rule-based bình thường; learning là fail-open.
Chuỗi 1 → 2 → 3+ chỉ xuất hiện ở vòng đầu, các vòng sau là setup-only có
chống lặp.

### 11.5. Paper Trade Tracker và Position Board tự động

Từ v3.4, mỗi setup LONG/SHORT đã qua gate được lưu độc lập với nhịp lấy mẫu
ML và tự theo dõi bằng **nến đã đóng**:

`WAIT_ENTRY → WAIT_CONFIRMATION → OPEN/PARTIAL_OPEN → TP1/SL/BE/TIME_STOP`

Giá live nằm trong vùng chỉ là trạng thái quan sát
`LIVE_TOUCH_PENDING_CLOSE`; nó không sửa lifecycle trong DB. Chỉ nến đã đóng
mới có thể chuyển sang `WAIT_CONFIRMATION`, và chỉ nến xác nhận mới tạo
`OPEN`. Vì vậy coin ở vùng entry có thể chưa xuất hiện ở bảng vị thế đang chạy.

Nếu vùng entry không được chạm hoặc retest không xác nhận trong thời hạn,
tracker lưu `NO_FILL_EXPIRED` hoặc `NO_CONFIRMATION_EXPIRED`; setup không
biến mất khỏi thống kê. Trạng thái, policy, funding snapshot, feature tại lúc
ra tín hiệu, MFE/MAE, gross-R, cost-R và net-R đều nằm trong cùng
`data/learning.db`. Mỗi lần chạm entry, fill, partial TP và đóng lệnh còn có
một event riêng trong `paper_trade_events`, nên restart bot không làm mất hay
nhân đôi lịch sử.

Tracker là mô phỏng quan sát, **không có code gửi lệnh tới sàn**. TP thống kê
theo lifecycle hiện tại là TP1 (mức đóng phần vị thế còn lại); TP2 vẫn được
lưu cùng plan để nghiên cứu policy tiếp theo.

Từ alpha.3, tài khoản giả định có correlation exposure gate point-in-time.
Correlation được tính trên return 1h đã đóng, mặc định 72 nến và tối thiểu 24
quan sát. PnL correlation đã điều chỉnh hướng LONG/SHORT: một LONG và một
SHORT tương quan dương được coi là hedge. Nếu cụm chứa lệnh mới vượt ba vị
thế, tracker vẫn giữ lệnh để học nhưng account ghi `BLOCKED_CORRELATION` và
không cộng lệnh đó vào margin/equity.
Nếu chưa đủ 24 return đồng bộ, mặc định fail-closed bằng cách gom các vị thế
cùng hướng vào một cụm tạm thời; có thể đổi qua biến môi trường nhưng không
khuyến nghị khi mục tiêu là bảo vệ tổng danh mục.

```powershell
python learning_cli.py paper-status
python learning_cli.py paper-board
python learning_cli.py paper-board --watch
python learning_cli.py paper-trades --limit 20
python learning_cli.py paper-trades --side LONG --status OPEN
python learning_cli.py paper-events PAPER_TRADE_ID_HERE
python learning_cli.py training-jobs --limit 20
python learning_cli.py policy-lab --latest
```

`main.py` in một **PAPER SNAPSHOT** ngay khi khởi động, trước khi bắt đầu quét
hàng trăm coin. Sau mỗi chu kỳ, **PAPER POSITION BOARD** được đặt ở cuối
terminal và tách thành ba khu vực:

- setup đang chờ entry/chờ nến xác nhận, giá hiện tại, khoảng cách tới vùng
  entry và số nến còn lại;
- vị thế đang LONG và đang SHORT, entry → mark, PnL giá %, gross-R, net-R ước
  tính, khoảng cách tới TP1/SL và tác động funding kỳ tới;
- tổng quan balance/equity tài khoản giả định, margin, PnL USDT đã chốt/chưa chốt.

Muốn bảng không bị các log quét đẩy lên trên, mở **terminal thứ hai** rồi chạy:

```powershell
python paper_board.py --watch --interval-seconds 5
# hoặc chạy qua cross-platform service manager:
python ops/service.py board
```

Lệnh cũ `python learning_cli.py paper-board --watch --interval-seconds 5` vẫn được hỗ
trợ. Board luôn có phần **SỰ KIỆN PAPER GẦN NHẤT**, nên sau khi một lệnh đóng
TP/SL hoặc setup hết hạn, nó vẫn còn hiển thị thay vì biến mất ngay.

Mỗi setup mới được push với trạng thái **CHỜ ENTRY**. Khi vòng đời đổi thật,
bot gửi một thông báo riêng cho `ĐÃ CHẠM ENTRY`, `ENTRY ĐÃ KHỚP`, `TP1`, `SL`,
`HÒA VỐN`, `TIME STOP` hoặc `KHÔNG KHỚP`; cùng event không bị gửi lại ở các
vòng quét tiếp theo.

Terminal thứ hai chỉ đọc SQLite nên không tạo thêm request tới sàn. Giá
`mark live`/`last live` do `main.py` ghi; nếu quá cũ, bảng sẽ
ghi rõ số phút cũ. `PnL giá %` vẫn là biến động giá theo hướng lệnh; dòng
`TÀI KHOẢN PnL~` là PnL USDT trên notional đã có leverage. Code không nhân
leverage lần hai.

Với trade đã `OPEN`, một REST monitor nhẹ đọc high/low của nến đang chạy mỗi
45 giây để cảnh báo sớm `INTRABAR_TP1_TOUCH`, `INTRABAR_STOP_TOUCH` hoặc
`INTRABAR_BOTH_TOUCH`. Cảnh báo mang nhãn **PROVISIONAL**, chống gửi trùng theo
trade/mức/cây nến và không đổi lifecycle. Khi nến đóng, `trade_lifecycle.py`
vẫn là nguồn sự thật duy nhất; cảnh báo được đánh dấu `CONFIRMED` hoặc
`INVALIDATED`. Xác nhận entry hoàn toàn không dùng luồng intrabar này.

`paper-status` tách riêng LONG/SHORT và hiển thị tổng setup, số đang chờ,
fill rate, no-fill, TP, SL, hòa vốn, time-exit, average net-R và profit factor.
Sau khi backfill nến thủ công, có thể yêu cầu cập nhật ngay:

```powershell
python learning_cli.py paper-update
```

Forward outcome từ tracker được gộp vào dataset `train-meta` với ưu tiên cao
hơn replay lịch sử nếu trùng cùng setup. Meta model vẫn chỉ là candidate,
không tự động can thiệp tín hiệu hoặc vốn thật.

### 11.6. Daily learning job và backtest ledger

Mặc định `main.py` nhận một job mỗi ngày lúc `00:15 UTC`. Mỗi job ghi trạng
thái `RUNNING/SUCCEEDED/SKIPPED/FAILED`, số lần thử, kết quả train candidate,
promotion decision, backtest active model ngoài mẫu, backtest retest plan và
outcome report. Dashboard chỉ đọc ledger này; không có nút train/promote.

```powershell
python learning_cli.py training-jobs --limit 20
```

Điều chỉnh trong `.env` nếu cần:

```env
LEARNING_DAILY_MAINTENANCE=true
LEARNING_DAILY_HOUR_UTC=0
LEARNING_DAILY_MINUTE_UTC=15
LEARNING_MAINTENANCE_STALE_HOURS=2
```

`SKIPPED` không phải lỗi: nó thường có nghĩa chưa đủ nhãn mới, chưa đủ lịch sử
hoặc đang trong cooldown. Candidate chỉ được promote khi vượt toàn bộ gate đã
có; `LEARNING_MODE=live` vẫn khóa auto-promotion.

### 11.7. Paper Portfolio — tài khoản giả định mặc định 100 USDT

`learning/paper_portfolio.py` tạo một ledger riêng trong `data/learning.db`.
Setup đang chờ entry chưa dùng vốn. Chỉ khi tracker xác nhận entry đã khớp,
portfolio mới cấp position size theo hai trần đồng thời:

```text
risk_budget = balance × 1%
margin_budget = balance × 1%
notional = min(risk_budget / khoảng_cách_SL, margin_budget × max_leverage_coin)
PnL_USDT = actual_risk_USDT × net_R
```

`net_R` đã trừ fee, slippage và funding. Vì leverage đã nằm trong notional,
PnL không được nhân leverage thêm lần nữa. Mặc định bot đọc max leverage từ
market metadata của coin; nếu sàn không trả field này thì dùng fallback 20x,
và mọi trường hợp đều bị hard-cap 125x.

Theo dõi nhanh:

```powershell
python paper_account.py
python paper_account.py --watch
python learning_cli.py paper-account
python learning_cli.py paper-account-history --limit 20
```

Các biến cấu hình:

```dotenv
PAPER_ACCOUNT_INITIAL_BALANCE_USDT=100
PAPER_ACCOUNT_RISK_PER_TRADE_PCT=1
PAPER_ACCOUNT_MAX_MARGIN_PER_TRADE_PCT=1
PAPER_ACCOUNT_FALLBACK_MAX_LEVERAGE=20
PAPER_ACCOUNT_HARD_MAX_LEVERAGE=125
PAPER_ACCOUNT_LEVERAGE_OVERRIDES=BTC=125,ETH=100,SOL=75
```

Balance chỉ thay đổi khi lệnh đóng; equity = balance + PnL chưa chốt. Mặc định
không hồi tố các lệnh đã đóng trước khi cài v3.7, nhưng vị thế đang mở được
nhận vào account ở chu kỳ đồng bộ kế tiếp. Muốn bắt đầu một ledger mới mà
không xóa lịch sử, chỉ cần đổi `PAPER_ACCOUNT_ID`.

Từ alpha.4, giới hạn `1%/lệnh` còn nằm bên trong hai trần danh mục:

```dotenv
PAPER_ACCOUNT_MAX_TOTAL_OPEN_RISK_PCT=4
PAPER_ACCOUNT_MAX_SAME_SIDE_OPEN_RISK_PCT=3
```

Ví dụ account 100 USDT chỉ cho tổng loss-at-stop đang mở tối đa 4 USDT và
tối đa 3 USDT cho riêng LONG hoặc SHORT. Nếu chỉ còn 0.35 USDT risk, lệnh mới
được thu nhỏ xuống 0.35 USDT; nếu không còn, setup vẫn đi hết lifecycle để tạo
dữ liệu học nhưng account ghi `BLOCKED_PORTFOLIO_RISK`. Dashboard hiển thị rõ
`ĐÃ CẤP VỐN`, `ĐÃ THU NHỎ` hoặc `KHÔNG CẤP VỐN`.

### 11.8. Exit Policy Lab — kiểm định TP/SL ngoài mẫu

Lab giải quyết riêng bài toán “đúng hướng nhưng chưa tới TP đã quay lại SL”.
Nó replay ba candidate cố định (TP theo R, partial TP, break-even và time-stop)
trên cùng dữ liệu point-in-time. Candidate chỉ được chọn trên đoạn research;
purge gap bằng toàn bộ horizon ngăn chồng outcome, sau đó mới đánh giá đúng
candidate đã chọn trên holdout mới hơn.

```powershell
python learning_cli.py policy-lab
python learning_cli.py policy-lab --latest
```

Kết quả `candidate_ready` chỉ là đề xuất đưa sang paper-validation. Lab không
tự sửa `TRADE_LIFECYCLE`, không tự thay TP/SL đang chạy và không đặt lệnh thật.
Nếu chưa đủ 100 lệnh đã fill, nó trả `insufficient_data` và không replay hàng
loạt candidate. Daily learning job tự chạy bước này và dashboard có khối
`EXIT POLICY LAB · RESEARCH ONLY` để xem delta expectancy trên holdout.

### 11.9. Truth & Execution Integrity (alpha.5)

Alpha.5 tách rõ ba khái niệm dễ bị nhầm trên dashboard:

- `TRONG VÙNG` chỉ là mark live chạm vùng; chưa phải một paper fill;
- `DATA_REPAIR_PENDING` là lifecycle tạm dừng vì thiếu nến và sẽ tự thử lại,
  không phải một lệnh thua hay kết quả cuối;
- `OPEN/PARTIAL_OPEN` mới là entry đã được nến đóng xác nhận. Paper account
  sau đó còn có thể từ chối cấp vốn vì quy tắc sàn, trần danh mục, tương quan
  hoặc circuit breaker; tracker vẫn theo dõi outcome của setup đó.

Kích thước position được kiểm tra thêm bằng snapshot exchange filters
(`stepSize`, min quantity/notional, contract size), giới hạn visible-depth và
spread quan sát. Đây là audit paper bảo thủ; bot vẫn không đặt lệnh thật.

Sizing dùng `risk equity = min(balance đã chốt, equity point-in-time)`. Nhờ
vậy lỗ chưa chốt làm giảm size lệnh tiếp theo, còn lãi chưa chốt không được
dùng để tăng rủi ro. Các circuit breaker mặc định chỉ ngừng **cấp vốn paper
mới**, không dừng thu thập outcome:

```dotenv
PAPER_ACCOUNT_MAX_DEPTH_PARTICIPATION_PCT=1
PAPER_ACCOUNT_CIRCUIT_BREAKERS_ENABLED=true
PAPER_ACCOUNT_MAX_DAILY_LOSS_PCT=3
PAPER_ACCOUNT_MAX_DRAWDOWN_PCT=10
PAPER_ACCOUNT_MAX_CONSECUTIVE_LOSSES=4
```

Order-book wall từ một lần fetch có thể bị rút ngay sau đó, nên không còn được
phép tự dịch Entry/TP. Chỉ wall visible-depth tồn tại qua nhiều snapshot mới
được dùng cho price adjustment:

```dotenv
LIQUIDITY_PERSISTENCE_MIN_OBSERVATIONS=3
LIQUIDITY_PERSISTENCE_TOLERANCE_BPS=35
LIQUIDITY_PERSISTENCE_MAX_AGE_SECONDS=600
LIQUIDITY_PERSISTENT_WALL_PRICE_ADJUSTMENT=true
```

Chi tiết migration và giới hạn mô phỏng nằm trong
`docs/changelog/CHANGELOG_V4_ALPHA5.md`.

### 11.10. Economic Setup Learning — shadow-only (alpha.6)

Alpha.6 không thay model hướng `P(up)`. Một module độc lập học hai câu hỏi sát
với hiệu quả giao dịch hơn:

- `P(fill trước expiry)` học trên cả setup đã fill và setup hết hạn không fill;
- `P(net-R > 0 | đã fill)` chỉ học trên lệnh thực sự khớp;
- expected net-R kết hợp hai xác suất với mức lời/lỗ R quan sát trong tập train.

Mọi feature đều được chụp tại thời điểm phát hiện setup. Outcome, MFE/MAE,
giá tương lai và fill-audit sau xác nhận không được đưa ngược vào feature.
Model chỉ được promote vào **SHADOW**: dự đoán xuất hiện trên thông báo,
terminal và Training App nhưng không loại/rerank setup, không đổi Entry/TP/SL
và không tác động cấp vốn paper.

```powershell
python learning_cli.py economic-status
python learning_cli.py train-economic
python learning_cli.py backtest-economic
```

Daily maintenance tự thử retrain khi đủ outcome mới, đủ thời gian và hết
cooldown. Candidate chỉ trở thành active shadow khi vượt đồng thời các gate
AUC, Brier, số setup ngoài mẫu, coverage, average utility-R và profit factor.

Alpha.6 cũng audit order book ngay sau khi nến đóng xác nhận entry. Snapshot
này đo spread/depth và khả năng fill giả định tại thời điểm bot nhận biết,
nhưng không hồi tố execution hay PnL của paper account. Xem chi tiết tại
`docs/changelog/CHANGELOG_V4_ALPHA6.md`.

### 11.11. Entry Policy Lab — research-only (alpha.7)

Alpha.7 tách failure của entry thành ba nhóm: giá không chạm vùng, giá đã
chạm nhưng nến không xác nhận, và lệnh đã fill nhưng net-R không tốt. Lab dùng
paper plan terminal cùng nến point-in-time trong SQLite để replay ba policy
cố định: chờ midpoint lâu hơn, xác nhận directional ở bất kỳ vị trí nào trong
vùng, và touch-only làm trần fill-rate chẩn đoán (không đủ điều kiện được chọn).

Candidate được chọn bằng **net-R trên mỗi setup**, trong đó no-fill bằng 0R,
trên đoạn research cũ hơn. Sau purge gap bằng toàn bộ tracking horizon, chỉ
candidate đã chọn mới được mở kết quả holdout. Candidate phải đồng thời tăng
fill-rate, tăng utility sau phí/funding, giữ expectancy sau fill, profit factor
và drawdown. Lab không tự đổi entry live, không rerank setup và không tác động
vốn paper.

```powershell
python learning_cli.py entry-policy-lab
python learning_cli.py entry-policy-lab --latest
```

Ở cổng kiểm định đầy đủ, lab chỉ mở holdout khi có ít nhất 300 outcome terminal
và 30 ngày quan sát của đúng `STRATEGY_VERSION` và `PLAN_POLICY_VERSION`.
Alpha.8 bên dưới bổ sung preview sớm trên research nhưng không hạ cổng này.

### 11.12. Progressive Entry Learning — preview sớm an toàn (alpha.8)

Alpha.8 không hạ cổng kiểm định cuối 300 outcome/30 ngày. Thay vào đó, khi có
ít nhất 120 outcome terminal và 2 ngày quan sát, Entry Policy Lab tự mở một
**research preview** để replay sớm các candidate cố định. Chỉ đoạn dữ liệu cũ
hơn được đọc; đoạn holdout mới hơn vẫn khóa hoàn toàn, không fetch nến và
không chấm kết quả.

Kết quả sớm có `status=research_preview`, `evidence_scope` bằng
`research_only_holdout_locked` và candidate tạm thời nằm trong
`preview_leader`. Đây chỉ là giả thuyết để theo dõi, chưa phải bằng chứng OOS:
bot không tự đổi entry, không lọc/rerank setup và không tác động vốn paper.
Khi đủ cổng 300 outcome + 30 ngày, lab quay lại quy trình research/purge/
holdout đầy đủ của alpha.7.

```powershell
python learning_cli.py entry-policy-lab
python learning_cli.py entry-policy-lab --latest
```

Các ngưỡng preview có thể cấu hình bằng
`ENTRY_POLICY_LAB_PREVIEW_MIN_TOTAL_TERMINAL`,
`ENTRY_POLICY_LAB_PREVIEW_MIN_OBSERVATION_DAYS`,
`ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_TERMINAL` và
`ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_FILLED`. Không nên hạ thấp hơn mặc định
chỉ để ép bot chọn candidate từ một nhúm lệnh.

### 11.13. Outcome Factory và workload isolation (alpha.9)

Alpha.9 tận dụng các nến lịch sử đã có để dựng thêm setup rule-based và theo
dõi Entry/TP/SL như một thí nghiệm shadow. Mỗi sample được ghi provenance
`historical_ohlcv_proxy` và `research_only=1`; scorer lịch sử cố tình tắt model
active để không nhìn ngược kết quả tương lai. Vì không có snapshot lịch sử của
order book, taker-flow, sentiment và derivatives, outcome này giúp tạo giả
thuyết sớm nhưng không thay thế paper forward evidence.

```powershell
python learning_cli.py outcome-factory-status
python learning_cli.py outcome-factory
```

Factory có cursor riêng cho từng coin và ngân sách cứng theo số coin, số mốc
và thời gian chạy. Daily maintenance tiếp tục từ cursor thay vì quét lại toàn
bộ database. Resolver/replay cũng chỉ truy vấn các row còn thiếu theo batch;
vòng scan live chỉ xử lý nguồn `live_scanner`, nên backlog research không thể
chiếm queue outcome của thị trường.

Dashboard hiển thị tiến độ factory, số sample/plan proxy và ngân sách mỗi job.
Tất cả vẫn là PAPER/READ-ONLY: factory không đổi entry live, không lọc/rerank
setup, không cấp vốn và không đặt lệnh.

### 11.14. Regime-aware evaluation (alpha.10)

Alpha.10 gắn regime ngay khi tạo signal sample và paper trade, chỉ từ ba
feature đã tồn tại ở thời điểm tín hiệu: `trend_score`, `adx_1h` và
`bb_bandwidth_pctile_1h`. Không có future bar, outcome, MFE/MAE hoặc dữ liệu
thị trường hiện tại nào được dùng để phân loại quá khứ.

Hai trục được giữ độc lập để không làm mất thông tin:

- cấu trúc: `TREND_UP`, `TREND_DOWN`, `RANGE`, `TRANSITION`, `UNKNOWN`;
- biến động: `LOW_VOL`, `NORMAL_VOL`, `HIGH_VOL`, `UNKNOWN_VOL`.

Classifier version chứa hash của toàn bộ threshold. Khi đổi cấu hình, tag cũ
không bị coi nhầm là cùng một định nghĩa; daily job backfill tăng dần theo
batch giới hạn, còn report có thể reconstruct trực tiếp từ `feature_json`.

```powershell
python learning_cli.py regime-evaluation
python learning_cli.py regime-evaluation --source paper
python learning_cli.py regime-evaluation --source historical
python learning_cli.py regime-evaluation --latest
```

Báo cáo đo fill-rate, positive net-rate, average/median net-R, utility-R trên
mỗi setup, profit factor và drawdown cho market/trend/volatility/alignment.
`paper_forward` và `historical_proxy` luôn nằm ở hai dataset riêng; một frame
có nhiều provenance sẽ bị từ chối thay vì bị gộp. Segment dưới 30 terminal
outcome hoặc 10 fill chỉ có nhãn `descriptive_only` và không tham gia xếp hạng
best/worst. Toàn bộ module là advisory-only: không lọc, rerank, đổi Entry/Exit,
cấp vốn hay đặt lệnh.

Lịch sử phiên bản: [V3](../changelog/V3_HISTORY.md) và [V4](../changelog/README.md).

Vòng đời nghiên cứu: [LAB_LIFECYCLE](../LAB_LIFECYCLE.md). Sáu report lab có
`lifecycle.status` (active/rejected/retired), tách biệt kết quả đánh giá `status`
hiện có. Lệnh `learning_cli.py lab-lifecycle --lab ID --scope SCOPE` đọc nhãn;
ghi quyết định cần lý do, tham chiếu review và revision hiện tại. Đây là review
thủ công, không tự chứng minh CI, tắt scheduler hoặc mở lại holdout. Bản nâng cấp
không reject/retire lab nào trên DB vận hành.

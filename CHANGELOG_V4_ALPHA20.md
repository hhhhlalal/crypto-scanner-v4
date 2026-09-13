# Alpha.20 — Market observability and entry timing labs

Phiên bản: `4.0.0-alpha.20-market-observability-labs`.
PAPER/READ-ONLY. Không đổi công thức signal/score, entry policy đang chạy,
phân bổ vốn hay logic exit. Không sửa `market_correlation.py`, `scanner_core.py`,
`predictor_model.py`, `price_projection.py`, `entry_policy_lab.py` hoặc `exit_policy_lab.py`.

## 1. Nến live và benchmark

- Panel **Nến và vùng giao dịch** nằm cạnh phần dòng vốn. Chọn một setup đang mở
  để xem 120 nến theo đúng timeframe của setup, entry, active SL, TP1 và TP2 nếu có.
  Khi nhiều setup cùng symbol, overlay thuộc setup đang chọn; menu có trade ID để phân biệt.
- Tái dùng **cùng DataCollector/exchange/session/rate limiter**. Một WebSocket
  OHLCV cho tối đa 100 cặp symbol/timeframe đang có setup, ghi SQLite theo lô mỗi giây.
  Một tác vụ REST riêng bù tối đa 120 nến cho một cặp mỗi giây, mỗi cặp không nhanh hơn
  60 giây. REST chậm không chặn WS hoặc ghi đè một sự kiện WS mới hơn.
- Endpoint `/api/v1/market-chart` được UI đọc mỗi khoảng 1 giây; tốc độ thực tế còn
  phụ thuộc sàn, mạng và SQLite. Nến đang hình thành có màu mờ; hiển thị tuổi nến và
  cảnh báo quá 15 giây. Tạm dừng hoặc ẩn tab sẽ ngừng các request biểu đồ.
- Đây là **giá giao dịch OHLCV**, khác **mark price** đang dùng hiển thị PnL.
  Không tạo OHLC giả từ mark ticks. Nến live nằm trong bảng `display_candles`,
  tối đa 160 hàng/cặp/timeframe; không đưa nến này vào `bars`, TA hay nhãn learning.
  Nến đã đóng trong `bars` là dữ liệu ưu tiên khi trùng timestamp.
- Live hiện hỗ trợ Binance/Binance USD-M production như Alpha.19. Nếu tắt
  `LIVE_PRICES_ENABLED`, dùng testnet/sàn khác, hoặc chỉ chạy `main.py --once`,
  panel vẫn đọc lịch sử SQLite và báo chờ/cũ; không lấy giá production thay sandbox.

**Hệ thống và giữ BTC:** đường xanh và vàng dùng cùng mốc bắt đầu và cùng vốn
ban đầu; chênh lệch hiển thị bằng **điểm phần trăm**, không phải tỷ lệ thắng.

Biểu đồ cũ chỉ lưu số dư sau các giao dịch đã đóng. Vì vậy bản này ghi thêm
`display_equity` mỗi phút khi mọi vị thế có mark mới. Khi chưa có hai quan sát,
đường xanh được ghi rõ **Balance đã chốt**, không dựng lại lịch sử equity giả.
Khi đủ dữ liệu, so sánh chuyển sang **Equity quan sát** từ lúc bắt đầu ghi nhận.
Quan sát được giữ tối đa 366 ngày. Các khoảng mất quan sát trên 3 phút không được
nối bằng đường equity liên tục.

BTC chỉ đọc `bars` đã có trong cùng `learning.db` và cùng exchange: ưu tiên 1h,
sau đó 15m/5m/1m. Mỗi quan sát dùng nến BTC đóng gần nhất **không muộn hơn**
quan sát đó, tuổi tối đa 1 giờ; bỏ mốc không có BTC phù hợp. Không dùng nến đang chạy
hay giá tải từ nguồn mới. Benchmark là buy-and-hold theo giá BTC/USDT của sàn,
**proxy bằng giá futures nếu DB chứa futures**, chưa trừ phí/slippage/funding của BTC;
không tuyên bố đây là lợi nhuận spot thực thi được. Các mốc không đồng thời tuyệt đối:
UI công khai timeframe và độ trễ tối đa. Không dùng benchmark để chỉnh risk/score.

## 2. Macro correlation — chỉ đo

Module root mới `macro_correlation.py` hoạt động độc lập với coin correlation.

| Asset | Adapter keyless | Định nghĩa / giới hạn |
|---|---|---|
| XAUUSD | [Stooq xauusd](https://stooq.com/q/d/?s=xauusd), CSV daily | Vàng spot USD/troy ounce; truy cập có thể bị challenge hoặc 503 |
| WTI | [Yahoo CL=F](https://finance.yahoo.com/quote/CL=F/history/), public chart | Futures tháng gần nhất, có ảnh hưởng rollover; không giả là WTI spot |
| DXY | [Yahoo DX-Y.NYB](https://finance.yahoo.com/quote/DX-Y.NYB/history/), public chart | Dollar Index; không thay bằng ETF UUP hay dollar index broad-weighted |

Các endpoint này không cần key trong request, nhưng **không có cam kết API/SLA**.
Trong môi trường kiểm thử, download trực tiếp bị lỗi DNS; kiểm tra web Stooq/Yahoo
cũng gặp challenge/503/429. Do đó chưa xác nhận được download live thành công cho cả ba.
CLI trả `unavailable` cùng tên nguồn/lỗi, không sinh dữ liệu và không âm thầm đổi
instrument. Nếu nhà cung cấp không cho tải, dùng CSV hợp lệ từ nguồn bạn có quyền truy cập.

```powershell
python learning_cli.py macro-correlation-collect
python learning_cli.py macro-correlation-status
python learning_cli.py macro-correlation-status --latest
python learning_cli.py macro-correlation-status --symbols BTC/USDT,ETH/USDT
```

Nhập file UTF-8 có cột `Date,Close`, ngày ISO `YYYY-MM-DD`; không tự thêm cuối tuần:

```powershell
python learning_cli.py macro-correlation-import --asset XAUUSD --csv gold.csv --source-url "https://example.com/your-data-source" --instrument "XAU/USD spot daily close, USD per troy ounce"
```

URL ví dụ trên là chỗ điền nguồn thật của file, không phải nhà cung cấp dữ liệu.
Mỗi nguồn/import có ID riêng; không nối hai nguồn thành một series.

- BTC và tối đa bốn coin cố định ETH/BNB/SOL/XRP; đây là universe nghiên cứu cố định,
  không phải khẳng định bảng xếp hạng vốn hóa hiện tại. Crypto lấy nến 1d đã đóng;
  nếu thiếu, ghép đúng 24 nến 1h đầy đủ. Không forward-fill nến thiếu.
- Dùng log return, Pearson rolling **30/90 ngày lịch**, tối thiểu **20/60 cặp return**.
  Không đo correlation trên mức giá. Giá không dương (kể cả WTI âm) vẫn được lưu
  nhưng cặp log return qua mức đó bị loại; series hằng số trả insufficient/null.
- Ghép **ngày phiên do provider cung cấp** với **ngày UTC của crypto**. Đây là daily
  date-aligned measurement, không phải các tick đóng cửa đồng thời. Yahoo dùng
  `exchangeTimezoneName` để xác định ngày, không dùng offset ET cố định.
- Không nội suy ngày nghỉ. Return thứ Hai của cả hai tài sản đều lấy từ endpoint
  thứ Sáu nếu đó là hai phiên liên tiếp của macro. Giá crypto cuối tuần không bị chèn
  vào series macro. Thiếu endpoint crypto hoặc macro có close null thì loại cặp đó.
- Chờ thêm trọn một ngày UTC sau ngày dữ liệu để loại nến daily chưa hoàn tất.
  Từng vintage/revision được lưu với `observed_at_ms` thật; không backdate ngày nhận.
  `--as-of-ms` chỉ đọc vintage và bars đã ingest trước cutoff; không được dùng future close.
  Rolling history tải hôm nay là mô tả **theo vintage hôm nay**, không phải bằng chứng
  có thể giao dịch từ quá khứ. Báo cáo cũ đã lưu được giữ nguyên.
- Bảng mới: `macro_daily_vintages`, `macro_correlations`, `macro_correlation_runs`.
  Dùng connection WAL/transaction ngắn của LearningStore. Dữ liệu macro không được
  import vào pipeline signal, score, training model hay quyết định paper.
- Stability báo số lần đổi dấu trên các endpoint cách nhau tối thiểu một window;
  dưới ba giai đoạn chỉ descriptive. Đây không phải kiểm định quan hệ nhân quả.
  Latest quá 7 ngày được báo stale. Thu thập chỉ chạy khi gọi CLI, không tăng tải scan.

## 3. Session breakout lab — ORB và Fibonacci độc lập

```powershell
python learning_cli.py session-breakout-lab
python learning_cli.py session-breakout-lab --latest
python learning_cli.py session-breakout-lab --source paper_plans
```

Mặc định dùng plan snapshot **historical_proxy** đã có của Outcome Factory đúng
strategy, policy và source. Không tự tạo tín hiệu mới, không lọc cohort theo outcome
đã thắng/thua/terminal; chọn theo snapshot có plan actionable và đã qua label horizon.
Nguồn `paper_plans` replay snapshot paper theo cùng nguyên tắc, có experiment riêng.
Hai provenance không trộn. Historical lấy tối đa tám snapshot trải theo thời gian
mỗi ngày UTC trong 366 ngày gần nhất (truy vấn bị chặn ở 10.000 hàng). Nếu quá 2.000
plan trưởng thành, lấy đều theo thứ tự thời gian để giữ cả đầu và cuối lịch sử.
Việc chọn mẫu không đọc outcome, label hay lợi nhuận. Metric mô tả cohort lấy mẫu
này, không đại diện cho toàn bộ lệnh theo tỷ trọng giao dịch thực tế của bot.
Hết dữ liệu thì trả `insufficient_data`.

**ORB:** nến vùng mở phiên là tổng vùng **09:30–09:45 America/New_York**. Có thể dùng
đúng một nến 15m, ba nến 5m hoặc 15 nến 1m, tuyệt đối không chia nến 1h thành nến nhỏ.
Sau khi vùng đóng, phải có một **nến đóng vượt high (LONG) hoặc low (SHORT)**.
Giá wick vượt vùng chưa đủ xác nhận. Replay chỉ bắt đầu ở biên nến timeframe của plan
không sớm hơn lúc biết breakout. Không dùng lại đoạn giá trước xác nhận để fill,
không kéo dài expiry/horizon; entry window giới hạn trong phiên Mỹ ngày đó.
Không có nến intraday phù hợp thì báo thiếu dữ liệu.

Lịch `learning/us_sessions.py` dùng `zoneinfo` cho DST, các ngày nghỉ NYSE/Good Friday/
Juneteenth từ 2022, ngày nghỉ đặc biệt 09-01-2025 và phiên đóng sớm. Phạm vi đã khóa
2020–2028; năm ngoài phạm vi trả unknown-calendar, cần cập nhật lịch trước khi nghiên cứu.
Nguồn: [NYSE core hours/holidays](https://www.nyse.com/markets/hours-calendars),
[NYSE 2025–2027 calendar](https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx).

**Fibonacci retracement:** lấy tối đa 120 nến đã đóng trước signal (ít nhất 20,
liên tiếp), pivot xác nhận bằng hai nến trái và hai nến phải đã đóng. Hai pivot
luân phiên gần nhất phải tạo low→high cho LONG hoặc high→low cho SHORT. Entry dự kiến
phải nằm trong band **38.2%–61.8%**, với **50%** được báo rõ. Đây là một band cố định,
không thử nhiều mức rồi chọn sau. Không dùng extension TP hoặc swing biết từ tương lai.

Kiến trúc kế thừa `EntryPolicyCandidate`, dùng simulator và **CostModel** hiện có
(fee, slippage, funding), giữ nguyên confirmation/partial/BE/time-stop của baseline.

1. Chia timestamp thành research 70% và holdout 30%. Purge bằng label horizon lớn
   nhất; nghiên cứu kết thúc nghiêm ngặt trước holdout sau purge.
2. Chạy baseline và hai filter độc lập trên research. Fill-rate, expectancy net R,
   profit factor và **net R trên mỗi setup gốc** đều được báo. Setup bị filter loại
   có utility 0R, vẫn ở mẫu số; thiếu dữ liệu thì loại **cả cặp** baseline/candidate
   và báo coverage. Không so mẫu đã lọc với một baseline khác cohort.
3. Paired moving-block bootstrap 2.000 lần, block ít nhất 7 ngày và lớn hơn horizon;
   toàn bộ coin cùng ngày đi chung block. Ít nhất 8 time blocks; research tối thiểu
   120 terminal/40 filled, holdout 60/20; coverage >=95%. Research dùng ngưỡng lower
   CI 2.5% >0 cho hai giả thuyết cố định (one-sided Bonferroni .05/2).
4. Chỉ candidate thắng research có bằng chứng đủ mới được ghi khóa vào
   `session_lab_experiments`, **trước** khi mở holdout. Holdout chỉ replay baseline
   và candidate này. Chạy lại trả kết quả đã khóa; thua holdout không mở candidate khác.
   Thay tham số hoặc nghiên cứu vòng tiếp theo cần thiết kế experiment mới trên dữ
   liệu chưa được xem; bản này không có nút reset/reopen holdout.
5. Tách regime qua `regime_evaluation.py` cho baseline và filter. Muốn đề xuất review
   entry lab phải có CI holdout dương, expectancy sau phí dương, PF >1, >=80% regime
   complete, ít nhất hai regime đủ 30 terminal/10 filled và không giảm utility ở
   các regime đủ mẫu. Mẫu nhỏ/unknown regime không được coi là đã kiểm chứng.

Ngay cả `review_candidate` cũng **chỉ là đề xuất** kiểm chứng tiếp trong Entry Policy
Lab; không tự đăng ký/promotion/canary hay sửa production. Kiểm thử dùng dữ liệu giả
lập xác định; chưa có kết quả lợi nhuận từ DB thực tế của người dùng.

## Cập nhật và xác nhận

Sau khi merge PR, cập nhật source, cài `requirements.txt` như bình thường và khởi
động lại `main.py` cùng `training_app.py`. Không cần xóa DB. Các bảng mới tự tạo
idempotent; dữ liệu paper, nhãn cũ và model giữ nguyên. Không có dependency biểu đồ
mới hoặc đổi framework; timezone database `tzdata` đã là dependency của pandas.
Nếu rollback code về Alpha.19, các bảng quan sát mới có thể để nguyên.

Kiểm thử: Python unit/regression, aiohttp API, Node SVG/ordering/freshness và compile.
Môi trường cục bộ không tải được Chromium nên chưa kiểm tra hiển thị bằng browser
thật; các kiểm thử DOM/SVG và API đã chạy. Live network/provider performance cần
xác nhận thêm trên máy chạy scanner.

Nguồn giao thức nến: [Binance USD-M market streams](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/market).

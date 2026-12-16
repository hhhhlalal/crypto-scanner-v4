# V3 History

Original changelogs preserved verbatim from commit `f521604ce0cacecf379ad9eb00e1df1c0765c108`.

## Contents

- [CHANGELOG_PAPER_BOARD_V3_5.md](#history-1)
- [CHANGELOG_PAPER_TRACKER_V3_4.md](#history-2)
- [CHANGELOG_PAPER_PORTFOLIO_V3_7.md](#history-3)
- [CHANGELOG_PAPER_VISIBILITY_V3_6.md](#history-4)
- [CHANGELOG_QUALITY_LIFECYCLE_V3_3.md](#history-5)
- [CHANGELOG_REALTIME_SETUP_V3.md](#history-6)
- [CHANGELOG_ADAPTIVE_LEARNING.md](#history-7)
- [CHANGELOG_VOLUME_FIRST.md](#history-8)


<a id="history-1"></a>

## CHANGELOG_PAPER_BOARD_V3_5.md

# Changelog v3.5 — Paper Position Board

## Kết quả

- Khi `main.py` vừa khởi động, trạng thái paper đã lưu được in ngay trước lúc
  quét; không phải đợi quét xong toàn bộ universe mới biết lệnh nào đang sống.
- Cuối mỗi chu kỳ có bảng riêng, luôn nằm gần con trỏ terminal:
  - setup `WAIT_ENTRY` / `WAIT_CONFIRMATION`;
  - vị thế `OPEN` / `PARTIAL_OPEN` tách riêng LONG và SHORT;
  - entry, mark, PnL giá %, gross-R, net-R ước tính, TP1/SL, funding và tuổi lệnh.
- Vị thế gần SL nhất được đưa lên đầu; setup đang nằm trong vùng entry được đưa
  lên đầu danh sách chờ.
- Có lệnh `python learning_cli.py paper-board --watch` để mở bảng riêng ở
  terminal thứ hai và tự refresh mà không gọi thêm API sàn.

## Tách dữ liệu live khỏi backtest

Ba cột `live_mark_price`, `live_mark_time_ms`, `live_mark_source` được migrate
idempotent vào `paper_trades`. Đây chỉ là snapshot hiển thị. Cột
`last_mark_price` từ nến đóng và lifecycle causal không thay đổi; giá intrabar
không được phép kích hoạt TP/SL hoặc đi vào dataset huấn luyện.

## Cấu hình

```dotenv
PAPER_BOARD_WAITING_LIMIT=15
PAPER_BOARD_POSITION_LIMIT=20
PAPER_BOARD_MARK_STALE_SECONDS=900
```

`PAPER_BOARD_POSITION_LIMIT` áp dụng riêng cho mỗi nhóm LONG và SHORT. Khi còn
nhiều bản ghi hơn giới hạn, bảng hiển thị số lượng bị ẩn thay vì âm thầm bỏ qua.

## Cách dùng khuyên nghị

Terminal 1:

```powershell
python main.py
```

Terminal 2:

```powershell
python learning_cli.py paper-board --watch --interval-seconds 5
```

PnL trên board là biến động giá theo hướng vị thế, chưa nhân đòn bẩy. Vì chưa
có giả định position sizing, board không bịa PnL theo USDT hay ROI tài khoản.


<a id="history-2"></a>

## CHANGELOG_PAPER_TRACKER_V3_4.md

# Changelog v3.4 — Persistent Paper Trade Tracker

## Đã bổ sung

- `learning/paper_trade_tracker.py`: đăng ký mọi setup LONG/SHORT đã qua gate
  và theo dõi tự động bằng nến đã đóng; không gọi API đặt lệnh.
- Hai bảng SQLite mới:
  - `paper_trades`: snapshot signal, plan, feature, funding, policy và outcome;
  - `paper_trade_events`: timeline bất biến `SIGNAL_CREATED`, `ENTRY_TOUCHED`,
    `ENTRY_FILLED`, `PARTIAL_TP`, `TP1`, `SL`, hết hạn...
- Lifecycle incremental không kết luận no-fill/open-expired khi chưa đủ nến.
- Policy quản lý lệnh được snapshot trên từng setup; thay `.env` sau này không
  viết lại kết quả của thí nghiệm đang chạy.
- Dedupe qua ID xác định và giới hạn số setup active mỗi coin để scan lặp mỗi
  phút không tạo hàng loạt lệnh giả.
- PnL theo R đã trừ fee, slippage và funding có dấu; ưu tiên settlement thật,
  fallback về funding snapshot point-in-time khi lịch sử chưa phủ đủ.
- Paper outcome được gộp, chống trùng và ưu tiên trong dataset meta-label.
  Meta model vẫn candidate-only, không tự can thiệp giao dịch.

## CLI mới

```powershell
python learning_cli.py paper-status
python learning_cli.py paper-trades --limit 20
python learning_cli.py paper-events <paper_trade_id>
python learning_cli.py paper-update
```

## Cấu hình mới

```dotenv
PAPER_TRACKER_ENABLED=true
PAPER_TRACKER_TIMEFRAME=15m
PAPER_TRACKER_HORIZON_BARS=48
PAPER_TRACKER_MAX_ACTIVE_PER_SYMBOL=1
```

`PAPER_TRACKER_HORIZON_BARS` phải không nhỏ hơn
`PLAN_ENTRY_EXPIRY_BARS`. Với mặc định 15m/48 nến, mỗi setup được quan sát tối
đa 12 giờ; time-stop hiện tại thường đóng sớm hơn nếu lệnh không tạo MFE đủ.

## Ý nghĩa thống kê

- `plans_total`: số setup duy nhất đã đăng ký;
- `no_fill_total`: entry không chạm hoặc chạm nhưng không có confirmation;
- `fill_rate_pct`: fill / (fill + no-fill), không tính setup vẫn đang chờ;
- `tp_rate_after_fill_pct`, `sl_rate_after_fill_pct`: mẫu số chỉ gồm lệnh đã
  fill và đã có outcome hợp lệ;
- `average_net_r_closed`, `profit_factor_net_r`: đã trừ chi phí/funding.

TP của lifecycle v3.4 là TP1. TP2 vẫn được snapshot để thiết kế và kiểm định
runner policy trong một phiên bản riêng, không đổi định nghĩa outcome giữa
chừng.



<a id="history-3"></a>

## CHANGELOG_PAPER_PORTFOLIO_V3_7.md

# Changelog v3.7 — Paper Portfolio 100 USDT

## Tài khoản và position sizing

- Thêm `learning/paper_portfolio.py`: ledger bền qua restart trong SQLite.
- Vốn ban đầu mặc định 100 USDT; balance chỉ đổi khi lệnh đã đóng.
- Entry chưa khớp không dùng vốn.
- Khi fill, risk tại SL tối đa 1% balance và margin tối đa 1% balance.
- Notional dùng max leverage của coin từ metadata sàn, có fallback 20x,
  override theo symbol và hard cap 125x.
- PnL USDT = actual-risk × net-R; net-R đã gồm fee, slippage và funding.
- Đồng bộ idempotent: restart/sync lặp không cộng PnL lần hai.

## Hiển thị

- Paper Board có khối vốn đầu, balance, equity, realized/unrealized PnL,
  drawdown, margin đang dùng và số lệnh thắng/thua.
- Mỗi LONG/SHORT mở hiển thị notional, margin, leverage, risk tại SL và PnL USDT.
- Thông báo fill/TP/SL được gắn sizing hoặc PnL tài khoản tương ứng.
- Thêm `paper_account.py`, `start_paper_account.bat`, CLI `paper-account` và
  `paper-account-history`.

## Tương thích

- DB hiện có được thêm `max_leverage_at_signal` và ba bảng portfolio bằng
  migration idempotent; không xóa bars, samples, model hay paper trades.
- Lệnh đóng trước lúc account được tạo không bị hồi tố mặc định. Lệnh đang mở
  được nhận vào ledger ở lần sync kế tiếp.


<a id="history-4"></a>

## CHANGELOG_PAPER_VISIBILITY_V3_6.md

# Changelog v3.6 — Paper Visibility

## Hiển thị và nhận diện phiên bản

- Thêm dấu phiên bản `3.6.0-paper-board` cho `main.py`, `learning_cli.py` và
  `paper_board.py`; `main.py` in banner lớn ngay khi khởi động.
- Thêm `paper_board.py` để không phụ thuộc subcommand khó nhớ và
  `start_paper_board.bat` để mở dashboard trực tiếp trên Windows.
- Board luôn có lịch sử event gần nhất, ngay cả khi không còn setup/vị thế mở.

## Trạng thái lifecycle rõ ràng

- Setup mới: `SETUP ĐÃ GHI NHẬN → CHỜ ENTRY`.
- Chạm vùng: `ĐÃ CHẠM ENTRY → CHỜ NẾN XÁC NHẬN`.
- Fill: `ENTRY ĐÃ KHỚP`.
- Sau fill: partial TP, TP1, SL, hòa vốn, time-stop hoặc data gap.
- Không fill: báo rõ setup hết hạn không khớp/không xác nhận.

Các transition mới được in thành một khối `!!!!` ở terminal và push ntfy một
lần. Setup notification đã mang trạng thái chờ entry nên event
`SIGNAL_CREATED` không bị gửi thành thông báo trùng thứ hai.

## Dữ liệu và an toàn

- `paper_trade_events` vẫn là nguồn audit chính; board đọc 10 event mới nhất
  theo mặc định, chỉnh bằng `PAPER_BOARD_RECENT_EVENTS_LIMIT`.
- Mark live chỉ để hiển thị PnL. TP/SL vẫn phải được kết luận bằng nến đóng.
- Không thêm code đặt lệnh thật, không xóa database và không đổi dữ liệu model.


<a id="history-5"></a>

## CHANGELOG_QUALITY_LIFECYCLE_V3_3.md

# Changelog v3.3

- Data Quality Gate v2: closed-candle, timezone/resolution-safe epoch, gap,
  alignment, duplicate conflict, stale, minimum-row và server clock cutoff.
- Retest lifecycle causal: confirmation, expiry, partial TP, break-even,
  time-stop, MFE/MAE và same-bar stop-first.
- Plan experiment registry: replay nhiều policy mà không ghi đè outcome cũ.
- Funding accounting dùng close-time bảo thủ của nến thoát.
- Outcome Analyzer theo net-R và phân nhóm.
- Meta-label trainer candidate-only, purge theo outcome thực, không tự nạp live.
- 50 automated tests bao phủ data quality, funding, lifecycle, replay,
  point-in-time meta features, LONG/SHORT, liquidity và notification order.



<a id="history-6"></a>

## CHANGELOG_REALTIME_SETUP_V3.md

# Realtime setup v3

## Bản vá v3.2 — funding-aware

- Lấy rate live, countdown, chu kỳ 1h/4h/8h, cap/floor, lịch sử gần,
  mark/index basis bằng API public Binance; rate live dùng một bulk request.
- Phân biệt đúng `LONG trả SHORT` khi rate dương và `SHORT trả LONG` khi âm.
- Entry bên trả phí được dịch về mép có lợi nhưng không ra khỏi vùng retest;
  bên nhận funding không được đuổi giá.
- Gate setup dùng R:R sau funding; funding cực đoan chỉ xác nhận squeeze khi
  volume cùng hướng, không tự tạo lệnh đảo chiều.
- SQLite lưu snapshot và lịch sử settlement; backtest cộng/trừ đúng dấu và
  chỉ tính các kỳ thật sự nằm trong khoảng giữ lệnh.
- Thêm `learning_cli.py collect-funding` cho database OHLCV đã có sẵn.

## Bản vá v3.1 — cân bằng LONG/SHORT

- Xác nhận bằng unit test rằng cả nhánh QUALIFIED LONG và QUALIFIED SHORT
  đều dựng được Entry/SL/TP và setup hạng B.
- Shortlist derivatives, order book và danh sách output giữ 35% slot cho mỗi
  phía khi cả LONG và SHORT đều có ứng viên đạt gate.
- Không ép hai chiều: nếu chỉ một phía đủ volume/trend/thanh khoản/R:R, bot
  chỉ gửi phía đó.

## Thông báo không lặp

- Vòng đầu giữ đúng thứ tự: tin thị trường → movers → từng setup.
- Từ vòng thứ hai chỉ gửi setup mới hoặc thay đổi đáng kể.
- Không còn gửi lại news/movers/`CHỜ SETUP` ở mỗi vòng.
- Setup đang còn hiệu lực nhưng không đổi sẽ không bị spam lại.
- Setup mất điều kiện rồi đủ chuẩn trở lại được coi là cơ hội mới.

## Quét nhanh hơn

- Nhịp mặc định 60 giây, tính từ lúc bắt đầu vòng trước.
- Cache OHLCV theo thời điểm đóng nến và cache kết quả TA theo signature.
- Một bulk ticker thay cho một ticker request trên mỗi coin.
- Chỉ fetch funding/OI/long-short cho tối đa 50 coin gần gate; cache 5 phút.
- Training LightGBM chạy nền, không chặn chu kỳ tín hiệu kế tiếp.

## Nhiều cơ hội hợp lệ hơn

- Hạng A giữ gate mạnh cũ.
- Hạng B nhận diện pha sớm hơn nhưng vẫn bắt buộc volume cùng phe, đa khung,
  retest, taker flow không đối nghịch và R:R tối thiểu 1.2.
- Shortlist liquidity tăng 14 → 24; output tối đa tăng 5 → 10.
- Không đặt quota tối thiểu: thị trường xấu vẫn có thể không phát lệnh.

## Nâng cấp `.env` cũ

Chạy trong PowerShell:

```powershell
.\upgrade_realtime_v3.ps1
```

Script chỉ cập nhật khóa hiệu năng/setup; giữ nguyên API key, secret và
`NTFY_TOPIC` hiện có.


<a id="history-7"></a>

## CHANGELOG_ADAPTIVE_LEARNING.md

# Adaptive Learning / Backtest Upgrade

## Data quality và point-in-time store

- Loại nến chưa đóng trước khi tính TA; phát hiện duplicate, giá trị OHLCV
  sai, missing interval và stale frame.
- SQLite WAL store cho bars, feature snapshots, labels, retest outcomes và
  model registry.
- Feature timestamp là thời điểm mọi dữ liệu đã thực sự sẵn sàng, không phải
  thời điểm scanner tình cờ chạy.

## Labels và backtest

- Triple-barrier labels theo ATR, có horizon cố định và sample weight thấp
  hơn cho label theo horizon close.
- Same-bar TP/SL được loại khỏi dataset directional và tính SL bảo thủ cho
  kế hoạch giao dịch.
- Mẫu có nến outcome đứt quãng bị loại (`INVALID_DATA_GAP`); TP cùng nến vừa
  fill không được tính thắng khi chưa biết intrabar path.
- Theo dõi entry fill, TP1, SL, expiry, MFE, MAE và R multiple.
- Cost model gồm fee hai phía, slippage hai phía và funding theo thời gian
  giữ lệnh thực tế; backtest dùng return tại barrier nếu đã thoát sớm.
- Event-driven backtester vào ở open nến kế tiếp, tránh look-ahead.

## Adaptive ML

- Feature ML volume-first, scale-neutral giữa các coin.
- Chronological split + purge gap + ba fold walk-forward.
- Platt calibration và lưu metadata cạnh model LightGBM.
- Candidate registry; active model chỉ được thay khi qua toàn bộ promotion
  gate về AUC, Brier, expectancy, số lệnh và drawdown.
- Backtest active model chỉ đọc vùng ngoài mẫu; dataset được cô lập theo
  `STRATEGY_VERSION` để tránh trộn schema cũ/mới.
- Auto-promotion bị khóa cứng trong `LEARNING_MODE=live`.

## CLI

- `collect`: backfill OHLCV; hỗ trợ `--top-liquid N --new-only` để tự chọn
  thêm perpetual USDT Futures thanh khoản cao và không tải lại coin đã đủ dữ liệu.
- `bootstrap`: tái tạo historical point-in-time features.
- `resolve`: gắn nhãn/outcome.
- `train`: train candidate và promotion gate.
- `backtest`: báo cáo active model + retest plans.
- `status`: kiểm kê bars/samples/model runs.

## Quality-of-life

- Tự sửa timeframe `1` thành `1d` nếu PowerShell diễn giải hậu tố Decimal.
- VWAP dùng bản UTC-naive nội bộ rồi gắn lại UTC, chấm dứt cảnh báo timezone
  lặp hàng nghìn lần khi bootstrap mà không thay đổi timestamp nguồn.


<a id="history-8"></a>

## CHANGELOG_VOLUME_FIRST.md

# Volume-first + Retest + Live Liquidity

## Luồng thông báo mới

1. Tin tức thị trường nổi bật và Fear & Greed.
2. Coin đang được đẩy/sập mạnh; giá phải đi cùng dòng volume.
3. Mỗi setup đạt chuẩn là một thông báo riêng. Nếu không có, hệ thống báo chờ.

## Logic tín hiệu

- Volume có hướng (buyer/seller), không còn cộng điểm bullish chỉ vì volume lớn.
- Trọng số: Volume 45%, Trend 30%, Derivatives 15%, News 10%.
- STRONG cần volume đúng phe, relative volume đủ lớn và đồng thuận đa khung.
- Shortlist được xác nhận thêm bằng taker `buyVol`/`sellVol` thật của Binance;
  phe taker ngược mạnh sẽ chặn setup.
- Bỏ backfill tín hiệu yếu.

## Entry và thanh khoản

- Entry là vùng chờ retest dựa trên hợp lưu POC/HVN/Value Area, breakout level,
  VWAP, EMA và Kijun; không mặc định dùng giá market hiện tại.
- Có Entry score, Setup score và trạng thái READY/WAIT_RETEST.
- Order book chỉ fetch cho shortlist, gom bid/ask thành cụm theo notional.
- Xác định imbalance, wall hỗ trợ entry và liquidity target theo hướng lệnh.
- Order book chỉ là lớp xác nhận phụ vì wall có thể bị rút/spoof.

## An toàn và vận hành

- Chuỗi ntfy được khóa để giữ đúng thứ tự 1 → 2 → 3+.
- Một message thất bại sẽ dừng chuỗi, tránh báo cáo bị mất phần đầu.
- `.env` thật và `.venv` không có trong gói bàn giao.
- `.env.example` chỉ chứa placeholder/cấu hình mẫu.

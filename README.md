# Crypto Scanner v4 — Training App Alpha

[Tối ưu điểm vào, SL và TP cho WAVE (P6–P11)](docs/WAVE_OPTIMIZER.md) chạy ngoại tuyến bằng `python -m learning.trade_optimizer data/learning.db --detail`. Kết quả thử nghiệm không tự thay đổi chiến lược đang chạy.

[Kiểm định WAVE trên giao dịch giấy](docs/WAVE_PAIRED_VALIDATION.md) dùng lệnh `python -m learning.wave_lab data/learning.db --walk` để so các phương án trên cùng tín hiệu và sổ mô phỏng 100 USDT.

[Kiểm định paper P0–P7](docs/PAPER_RESEARCH_P0_P7.md) hướng dẫn thu tín hiệu RSI, phát lại hai sổ, huấn luyện ngoại tuyến và đánh giá PnL sau chi phí vận hành.

Bản cập nhật single-entry: đã bỏ DCA, thêm chế độ `SCALP_ONLY`, khớp paper bằng
bid/ask và đo độ trễ. Xem [cấu hình, replay và kế hoạch kiểm chứng](docs/SINGLE_ENTRY_SCALP.md).

**Hiện tại: Alpha.32 — thống nhất sizing và sửa cờ FVG/VWAP.**
Chi tiết P8 và phần còn lại: [Sizing correctness](docs/P8_SIZING_CORRECTNESS.md).
Chi tiết P7: [Research PWA](docs/P7_RESEARCH_PWA.md).
Chi tiết P6: [Adaptive governance](docs/P6_ADAPTIVE_GOVERNANCE.md).
Chi tiết P5: [Scalp research](docs/P5_SCALP_RESEARCH.md).
Chi tiết và checklist đã làm/chưa làm: [P4 data integrity](docs/P4_DATA_INTEGRITY.md). Các mốc trước: [P3 performance](docs/P3_PERFORMANCE.md), [P2 risk/execution](docs/P2_RISK_EXECUTION.md).
Chi tiết, cấu hình và phần còn lại: [P1 correctness](docs/P1_CORRECTNESS.md).
Hướng dẫn bật worker: [DERIVATIVE_OBSERVER](docs/DERIVATIVE_OBSERVER.md).
Hướng dẫn kiểm tra bản nâng cấp: [MARKET_MEMORY](docs/MARKET_MEMORY.md).
Triển khai Ubuntu x64/ARM64: [LINUX_DEPLOYMENT](docs/LINUX_DEPLOYMENT.md).
Bộ cài không tự bật scanner; cần chuyển dữ liệu và cấu hình trước khi start.
Changelog: [Alpha.22](docs/changelog/CHANGELOG_V4_ALPHA22.md).
`VERSION.txt` là nguồn phiên bản duy nhất; `APP_VERSION` đọc file này khi ứng dụng
khởi động. `python learning_cli.py --version` in đúng một dòng giống `VERSION.txt`.
Khi bump release, chỉ sửa `VERSION.txt` và cập nhật changelog tương ứng; giữ file
này cạnh `app_version.py` khi đóng gói/copy source. Xem
[changelog Phase 1](docs/changelog/CHANGELOG_V4_ALPHA21.md). PR confluence cần đối chiếu
phân bố grade trên `bars` thực tế trước merge; ngưỡng vẫn là 0.65/0.58.
Scanner health chạy độc lập trong `main.py`; xem [review bản push mới](docs/reviews/2026-09-19-upstream-review.md).
Bật push bằng `NTFY_ENABLED=true` và topic đã cấu hình. Health mặc định cảnh báo sau
3 chu kỳ lỗi, 5 phút rate-limit kéo dài, 10 phút report chưa gửi được; heartbeat mỗi giờ.
Các ngưỡng `SCANNER_HEALTH_*` nằm trong `.env.example`. Health trong process không
thay thế watchdog bên ngoài khi process chết; giữ PAPER/READ-ONLY.

Mục 2.1 dùng một implementation tại `learning/session_breakout_lab.py`; file ở root
chỉ giữ import tương thích. Dùng duy nhất `.env.example` (đã hợp nhất `env.example`).
Cấu hình lab/regime được lưu trước khi mở holdout; đổi `.env` không mở lại kết quả đã chốt.
Selection cũ chưa hoàn tất nhưng thiếu snapshot sẽ báo `blocked_missing_config_snapshot`;
không xóa bản ghi để thử lại trên cùng holdout. Chi tiết tại
[changelog Phase 2](docs/changelog/CHANGELOG_V4_ALPHA21_PHASE2.md) và
[đánh giá cắt gọn](docs/reviews/2026-09-19-simplification.md).

Xem nhanh 10 trạng thái bằng `python learning_cli.py overview`; thêm `--json`
để lấy các dòng có cấu trúc. Các lệnh status cũ và JSON của `status` giữ nguyên.
Overview gọi lại các hàm status/cache, không chạy research, bootstrap, training,
repair hoặc promotion. Macro dùng báo cáo đã lưu (như `macro-correlation-status --latest`).
Constructor hiện có vẫn có thể khởi tạo bảng SQLite còn thiếu; đây không phải
kết nối DB read-only cưỡng chế. Thời gian hiển thị UTC, không có timestamp thì `-`;
`reported` chỉ xác nhận đọc được dữ liệu, không xác nhận scanner khỏe hay lab đạt gate.
Trạng thái được giữ theo nguồn; không tự gắn `stale` bằng một ngưỡng tuổi mới.
Dòng `status` tóm tắt dataset qua `LearningStore.status()`; lỗi ở một dòng hiện
`error` và loại exception, các dòng khác vẫn tiếp tục. Lệnh trả exit code 0 khi
bảng được tạo, kể cả có dòng lỗi: script giám sát cần kiểm tra `rows[].status`.

Mục 3.1a tách trình tự gate/validation/publication và chuyển policy sang kernel.
Mục 3.1b chuyển model sang cùng kernel cho state/audit và rollback, sau khi CI
policy xanh. Giữ transaction và gate cũ; model không đạt gate vẫn trả
`promotion_blocked`. Hai migration nằm trong hai PR riêng. Xem
[changelog Phase 3](docs/changelog/CHANGELOG_V4_ALPHA21_PHASE3.md) và
[đối chiếu hai luồng governance](docs/reviews/2026-09-20-governance-kernel.md).

Mục 3.2 chia định nghĩa cấu hình thành `config/base.py`, `config/labs.py` và
`config/governance.py`. `config/__init__.py` nạp môi trường, re-export toàn bộ
tên cũ, tạo 38 singleton và validate theo thứ tự cũ. Mọi `from config import X`
vẫn dùng như trước; không cần sửa caller hay `.env`.

Các chức năng quan sát thị trường của Alpha.20 tiếp tục hoạt động:
Panel nến live dùng DataCollector, có overlay entry/SL/TP và so sánh hệ thống với BTC.
Macro correlation đo vàng/WTI/DXY ở chế độ shadow; ORB/Fibonacci được kiểm chứng
offline với research/holdout riêng, không thay đổi tín hiệu hay entry production.
Xem [hướng dẫn Alpha.20](docs/changelog/CHANGELOG_V4_ALPHA20.md), gồm giới hạn nguồn macro,
ý nghĩa benchmark và các lệnh chạy lab. Giá mark/PnL và quản lý model
[Alpha.19](docs/changelog/CHANGELOG_V4_ALPHA19.md) tiếp tục hoạt động.
Phục hồi nến/lệnh và thử nghiệm ablation Alpha.18 vẫn có trong
[hướng dẫn Alpha.18](docs/changelog/CHANGELOG_V4_ALPHA18.md).

Hệ thống Python bất đồng bộ quét động các cặp USDT Futures đủ thanh khoản,
ưu tiên **volume có hướng**, tìm **vùng hồi/retest** thay vì đuổi giá, đọc
**order book live** và có thể gửi chuỗi thông báo có thứ tự bằng **ntfy**.
Push điện thoại mặc định tắt; Telegram đã được loại bỏ khỏi luồng chính.

> ⚠️ Đây là công cụ hỗ trợ phân tích định lượng, không phải lời khuyên đầu tư.

## 1. Có cần server public không?

**Không.** Nếu bạn bật thông báo, scanner chỉ POST qua `ntfy.sh`
nội dung vào `https://ntfy.sh/<topic>`, còn bạn nhận push trên điện thoại bằng
app ntfy hoặc xem trực tiếp trên web app.

Dashboard v4 chạy **local** tại `http://127.0.0.1:8765`, đọc cùng SQLite với
scanner và không cần port-forward, domain hay VPS. Mặc định máy khác trong
mạng cũng không truy cập được dashboard này.

Nếu muốn dùng push điện thoại, bạn chỉ cần:

1. Cài app ntfy trên điện thoại.
2. Subscribe vào đúng `NTFY_TOPIC`.
3. Scanner POST tín hiệu tới topic đó.

Không cần mở port, port-forward, domain, VPS hay Cloudflare Tunnel.

## 2. Cấu trúc

```text
crypto_scanner/
├── main.py
├── config/
├── notifier.py          # NtfyNotifier + webhook JSON tùy chọn
├── data_collector.py
├── sentiment_analyzer.py
├── ta_engine.py
├── volume_profile.py     # POC/Value Area/HVN/LVN — Entry/SL/TP theo thanh khoản
├── liquidity_engine.py   # Cụm bid/ask live, imbalance, liquidity target
├── price_projection.py    # Dự đoán giá (Measured Move + Fibonacci Extension)
├── scalp_engine.py       # Triple Screen scalping (Elder) + RSI đa khung
├── market_data.py         # Vốn hóa/FDV/rủi ro pha loãng (CoinGecko keyless)
├── market_correlation.py  # Tương quan BTC — chọn coin hưởng lợi từ tin vĩ mô
├── news_monitor.py        # Cảnh báo tin breaking NHANH + tin vĩ mô Fed
├── predictor_model.py
├── scanner_core.py
├── learning_cli.py        # Collect/bootstrap/label/backtest/train/status
├── paper_board.py         # Dashboard paper độc lập, dễ gọi trong terminal 2
├── paper_account.py       # Balance/equity/PnL USDT của tài khoản giả định
├── training_app.py        # Launcher mở ML Console trên Unified Web App (port 8766 /ml)
├── ops/service.py         # Trình quản trị dịch vụ đa nền tảng (web, board, account, scanner)
├── app_dashboard/
│   ├── service.py         # Hợp đồng snapshot; tái dùng tracker/portfolio
│   ├── web.py             # API aiohttp + security headers
│   └── static/            # Giao diện responsive, không gọi dịch vụ ngoài
├── app_version.py         # Dấu phiên bản để phát hiện đang chạy nhầm bản cũ
├── learning/
│   ├── data_quality.py    # Chỉ dùng nến đã đóng, gap/stale/duplicate gate
│   ├── feature_schema.py  # Schema feature dùng chung, dependency-light
│   ├── store.py           # SQLite point-in-time + outcome/model registry
│   ├── historical.py      # Backfill OHLCV + historical feature bootstrap
│   ├── backtest.py        # Cost-aware và event-driven backtest
│   ├── trade_lifecycle.py # Confirmation/expiry/partial/BE/time-stop causal
│   ├── outcome_analyzer.py# MFE/MAE/net-R và failure-mode report
│   ├── regime.py          # Tag trend/volatility từ feature signal-time
│   ├── regime_evaluation.py # Report theo regime, tách paper/proxy
│   ├── meta_label.py      # Candidate filter nhận/bỏ setup; chưa nối live
│   ├── economic_learning.py # P(fill), P(lãi|fill), expected net-R shadow
│   ├── active_learning.py # Chọn mẫu shadow, bổ sung có giới hạn vào train xác suất
│   ├── learning_efficacy.py # Đối chứng cùng holdout, cổng hiệu quả học và audit bất biến
│   ├── paper_portfolio.py # Sizing 1%, leverage, ledger và PnL USDT
│   ├── trainer.py         # Purged walk-forward + calibration/promotion
│   └── pipeline.py        # Tích hợp vòng lặp tự học vào scanner
├── utils/
├── models/
├── logs/
├── requirements.txt
├── .env.example
├── QUICKSTART_LEARNING.md
└── README.md
```

## 3. Cài đặt

**Python khuyến nghị: 3.10 trở lên.** Bản này dùng `pandas-ta-classic`, nên không bị lỗi khi bạn đang dùng Python 3.10.

### Windows PowerShell

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

### Linux/macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Mặc định hệ thống không gửi ra app:

```env
NTFY_ENABLED=false
NTFY_TOPIC=
```

Scanner, paper tracker, tài khoản giả định và Training App vẫn hoạt động đầy
đủ ở chế độ này. Nếu muốn bật lại push ntfy, đổi:

```env
NTFY_ENABLED=true
NTFY_TOPIC=replace-with-your-private-random-topic
```

Nên dùng topic dài và khó đoán. Topic public có thể bị người khác biết nếu bạn
chia sẻ nó; vì vậy không dùng tên quá dễ đoán như `crypto`, `signal` hoặc
`scanner`.

## 4. Nhận tín hiệu trên điện thoại

Trong app ntfy, subscribe vào:

```text
replace-with-your-private-random-topic
```

Hoặc mở:

```text
https://ntfy.sh/app
```

và subscribe cùng topic.

## 5. Chạy scanner

```bash
python main.py --version
python main.py
```

Bản hiện tại phải in đúng:

```text
Crypto Scanner 4.0.0-alpha.10-regime-aware-evaluation
```

Nếu không thấy chuỗi trên, thư mục đang chạy chưa được cập nhật lên v4 alpha.

Chạy một vòng để test:

```bash
python main.py --once
```

### 5.1. Mở Training App v4

Giữ `python main.py` chạy ở terminal thứ nhất. Ở terminal thứ hai:

```powershell
python training_app.py
# hoặc chạy qua cross-platform service manager:
python ops/service.py web
```

Trình duyệt sẽ tự mở `http://127.0.0.1:8766/ml`. Bảng giá/PnL cập nhật mỗi 1
giây sau phản hồi; các báo cáo còn lại mỗi 5 giây. Dashboard hiển thị:

- equity, balance, PnL đã chốt/chưa chốt và drawdown;
- setup đang chờ entry, live vừa chạm vùng, chờ nến đóng/xác nhận và số nến còn lại;
- một bảng vị thế đã khớp thống nhất, ghi rõ LONG/SHORT, PnL giá, PnL tài
  khoản, trạng thái cấp vốn, TP/SL, funding và cảnh báo intrabar;
- lịch sử lệnh đóng, fill rate, TP/SL rate và profit factor;
- số nến/sample/nhãn, độ phủ funding, model candidate và nhật ký daily job.

Nhấp vào một setup hoặc lệnh để mở toàn bộ timeline lifecycle. App này chỉ
đọc snapshot: không đặt lệnh, không tự đóng lệnh, không train và không gọi API
sàn. `main.py` vẫn là tiến trình cập nhật dữ liệu và nhận daily learning job.

Badge trong Entry Queue có nghĩa chính xác:

- `CHỜ ENTRY`: giá chưa chạm vùng;
- `LIVE CHẠM · CHỜ NẾN ĐÓNG`: giá intrabar đang trong vùng nhưng **chưa khớp**;
- `ĐÃ CHẠM · CHỜ XÁC NHẬN`: một nến đóng đã chạm vùng nhưng chưa có nến xác nhận;
- chỉ `OPEN/PARTIAL_OPEN` mới xuất hiện trong **Vị thế paper đã xác nhận
  khớp** và có PnL giá;
- `ĐÃ CẤP VỐN` nghĩa là lệnh tác động equity tài khoản 100 USDT;
- `CHỈ THEO DÕI` nghĩa là tracker vẫn đo outcome để học nhưng tài khoản không
  cấp vốn (ví dụ cụm tương quan đã đủ ba vị thế).

Nếu mark quá cũ, app ghi `GIÁ CŨ TRONG VÙNG`; trạng thái này tuyệt đối không
được coi là fill. Cách tách này giữ backtest causal và tránh biến một lần giá
intrabar lướt qua vùng thành lệnh paper giả.

Chu kỳ đầu tiên sau khi khởi động gửi theo đúng thứ tự:

```text
1. Tin tức thị trường nổi bật + Fear & Greed
2. Danh sách coin đang được đẩy / sập mạnh (giá phải đi cùng volume)
3+. Mỗi setup hợp lệ là một thông báo riêng
```

Từ chu kỳ thứ hai, bot **không gửi lại news, movers hoặc setup cũ**. Nó chỉ
gửi setup mới hoặc setup thay đổi đáng kể: đổi hướng/hạng, chuyển trạng thái
entry, score lệch ít nhất 5 điểm, vùng Entry/SL/TP dịch ít nhất 0.25 ATR,
funding đổi tối thiểu 5 bps/đổi dấu hoặc vừa qua một kỳ settlement.
Không có cơ hội mới thì bot im lặng; breaking news thực sự mới vẫn chạy qua
monitor độc lập.

Nếu đang nâng cấp từ bản trước và muốn giữ nguyên API key/topic trong `.env`,
chạy một lần:

```powershell
.\upgrade_realtime_v3.ps1
```

Sau đó migration SQLite chạy tự động. Để chấm lại những TradePlan lịch sử
đã được snapshot bằng lifecycle mới mà không ghi đè kết quả cũ:

```powershell
Copy-Item .\data\learning.db .\data\learning.backup.db
python learning_cli.py status
python learning_cli.py replay-plans
python learning_cli.py analyze-outcomes
python learning_cli.py meta-status
python learning_cli.py train-meta
```

`train-meta` luôn tạo **candidate-only**; scanner không tự nạp model này.
Chi tiết từng lỗi, file được vá và dữ liệu còn thiếu nằm trong
`PATCH_MAP_V3_3.md`.

Log `LEARNING.data_quality` cho biết số frame bị loại và 5 nguyên nhân phổ
biến nhất. Nếu số setup giảm, kiểm tra mục này trước khi nới score/R:R; dữ
liệu gap hoặc stale không nên được biến thành tín hiệu chỉ để tăng số lệnh.

## 6. Cách hệ thống "đón sóng" và tính trend đa phương pháp

Đây là phần lõi trả lời câu hỏi *"nên LONG hay SHORT, và độ tin cậy tới đâu"*.

### 6.1. Điểm trend từ 11 vote, đồng thuận từ 4 nhóm

Mỗi khung thời gian (15m/1h/4h/1D) được **11 phương pháp kỹ thuật**
chấm điểm bằng phiếu bầu +1 (bullish) / -1 (bearish) / 0 (trung lập):

1. EMA Ribbon (20/50/200) thẳng hàng
2. Giá so với EMA200
3. Động lượng MACD histogram
4. MACD line cắt signal line
5. RSI so với mốc 50
6. Stochastic RSI cắt K/D
7. Hướng SuperTrend
8. **ADX/DI** — sức mạnh xu hướng; nếu ADX thấp (thị trường sideway) thì
   bỏ phiếu trung lập thay vì ép có hướng
9. **Donchian Channel breakout** — "đón sóng": giá phá đỉnh/đáy N-kỳ =
   một con sóng xu hướng mới có thể đang bắt đầu (nguyên lý Turtle Trading)
10. **Ichimoku Cloud** — vị trí giá so với đám mây (xác nhận đa đường)
11. **Rate of Change (ROC)** — động lượng giá đang mạnh dần hay yếu dần

Điểm trend 0–100 tiếp tục dùng đủ 11 vote thô. `confluence_ratio` gộp vote
theo bốn nhóm trước khi tính tỷ lệ đồng thuận:

| Nhóm | Các vote |
|---|---|
| `trend_structure` | EMA ribbon, giá/EMA200, SuperTrend, Ichimoku |
| `momentum_oscillator` | MACD histogram, MACD cross, RSI, StochRSI, ROC |
| `trend_strength_filter` | ADX/DI |
| `breakout` | Donchian breakout |

Trong nhóm, phía có nhiều vote có hướng hơn nhận +1/-1; hoà là 0. Nhóm
trung lập không vào mẫu số; tất cả trung lập trả 0.5. Vote chưa được ánh xạ
có nhóm riêng `method:<name>`. Nhóm theo công thức không đồng nghĩa độc lập
thống kê; 1.0 cũng có thể chỉ đến từ một nhóm có hướng. Tỷ lệ mới không
nhất thiết luôn thấp hơn tỷ lệ cũ.

Sau trộn trọng số timeframe, tỷ lệ vẫn có nhiều mức trung gian. Default
STRONG 0.65 và QUALIFIED 0.58 được giữ lại để review bằng dữ liệu thực tế.
Một khuyến nghị **STRONG LONG/SHORT (hạng A)** chỉ xuất hiện khi Total_Score vượt
ngưỡng, `confluence_ratio >= 65%`, trend đúng hướng **và** dòng volume đúng
phe trên đủ khung thời gian (`volume_alignment_ratio`).
Setup **QUALIFIED (hạng B)** dùng một gate sớm hơn nhưng vẫn bắt buộc volume
cùng phe, relative volume, đa khung, trend, vùng retest và R:R. Hạng B nên giảm
size so với A. Nếu còn thấp hơn gate B, hệ thống báo `WEAK_*` và **không đưa ra
Entry/SL/TP**.

Feature ML mang tên `confluence_ratio` vẫn giữ tỷ lệ vote thô đã dùng để
train model; `TAResult.legacy_confluence_ratio` giữ giá trị này. Nhờ đó vector
ML, P(up), Total_Score và hướng nền không bị đổi bởi phép đo family. Gate,
phần đóng góp confluence trong `setup_score` và `setup_grade` có thể đổi.
Gate TIDE của scalp giữ phép đo vote thô để timing entry hiện có không đổi.

Đối chiếu offline bằng các hàm TA/scorer/finalizer hiện có, không gọi API:

```powershell
python learning_cli.py confluence-audit --db data/learning.db --max-samples 240 --stride 4 --output confluence-audit.json
```

Lệnh chỉ đọc DB, không tạo/migrate DB hoặc mở holdout. Báo cáo gồm phân bố
A/B/none cũ–mới, bảng chuyển grade, coverage, nhóm theo từng timeframe và
ngưỡng đã dùng. Mỗi timeframe cần ít nhất 210 nến warmup, cửa sổ không có gap
và chỉ dùng nến đã đóng tại signal-time. ML tắt, sentiment/derivatives trung
lập, thiếu order book/taker lịch sử: đây là đối chiếu **historical proxy**,
không phải kết quả PnL hay tái hiện đầy đủ setup live. `insufficient_data`
không được coi là đã hoàn tất điều kiện so sánh trước merge.

### 6.2. Xu hướng ngắn hạn vs trung hạn

`short_term_score` (trung bình 15m+1h) và `medium_term_score` (trung bình
4h+1D) được tách riêng trong mỗi kết quả — nếu 2 nhóm lệch hướng nhau, đó
thường là dấu hiệu một đợt hồi kỹ thuật (pullback) chứ chưa chắc đảo chiều
xu hướng lớn.

### 6.3. Tính trend theo tin tức (news catalyst) — MIỄN PHÍ, không cần API key

`sentiment_analyzer.py` quét trực tiếp **RSS công khai** của các trang tin
crypto lớn (Cointelegraph, CoinDesk, CryptoSlate, NewsBTC, Decrypt,
Bitcoin.com — danh sách đầy đủ ở `config.RSS_FEED_URLS`) để phát hiện
**catalyst** — sự kiện có khả năng tạo sóng giá ngay lập tức (ETF approval,
hack, listing, lawsuit...). Không cần đăng ký, không cần API key nào —
khác với CryptoPanic trước đây (yêu cầu token) và CryptoCompare/CCData
(mới bắt đầu yêu cầu key từ giữa 2026).

Kiến trúc quan trọng: toàn bộ feed RSS được tải **1 LẦN DUY NHẤT** mỗi chu
kỳ quét (không phải 1 lần/coin), sau đó lọc cục bộ theo từng coin bằng bảng
bí danh tên coin (`config.COIN_NAME_ALIASES`) — nhờ vậy hệ thống scale tốt
lên hàng trăm coin mà KHÔNG tăng số lượng request mạng. Catalyst phát hiện
được hiện trong báo cáo (🔥) và cộng/trừ trực tiếp vào Sentiment_Score, vốn
lấy Fear & Greed Index làm baseline (do không còn vote cộng đồng như
CryptoPanic trước đây).

### 6.4. Quét không giới hạn 100 coin — lọc theo thanh khoản thay vì thứ hạng

Trong code, `SCANNER.top_n_symbols` mặc định là `None` (không giới hạn). File
`.env.example` đặt `TOP_N_SYMBOLS=150` làm cấu hình khởi đầu an toàn hơn cho
rate-limit; để trống biến này nếu muốn quét
**TẤT CẢ** cặp USDT đạt ngưỡng thanh khoản tối thiểu
(`SCANNER.min_quote_volume_usdt`, mặc định 300,000 USDT/24h), thường ra
**200-400+ coin** tuỳ thời điểm thị trường thay vì chỉ 100. Ngưỡng thanh
khoản đóng vai trò "bộ lọc chất lượng" thật sự: coin thanh khoản quá thấp
dễ trượt giá mạnh khi vào/ra lệnh, không phải cơ hội thực sự dù điểm kỹ
thuật đẹp tới đâu. Chỉnh qua `.env`:
```
TOP_N_SYMBOLS=          # để trống = không giới hạn, hoặc đặt số cụ thể
MIN_QUOTE_VOLUME_USDT=300000
```
Scanner mặc định bắt đầu chu kỳ mới mỗi **60 giây**. OHLCV được cache theo
thời điểm đóng nến (không tải lại 1h/4h/1d vô ích), TA được cache theo
signature nến, ticker dùng một bulk request; funding/mark/index dùng thêm một
bulk request refresh 60 giây, còn lịch sử funding/OI/L-S chỉ fetch cho tối đa
50 coin gần gate và cache 5 phút. Vì vậy tăng tần suất không đồng nghĩa
nhân toàn bộ request theo số coin. Nếu sàn trả HTTP 429, tăng
`SCAN_INTERVAL_SECONDS` lên 90–120 thay vì hạ bộ lọc thanh khoản.

### 6.5. Volume-first và Entry chờ retest

`Volume_Score` là điểm **có hướng**: 100 = buyer kiểm soát, 0 = seller kiểm
soát. Hệ thống trộn CMF/close-location, signed candle volume, relative volume,
VWAP và trạng thái mở rộng biến động. Volume lớn không còn mặc định cộng điểm
bullish; nếu volume bán tăng mạnh, điểm phải nghiêng SHORT. Trọng số mặc định:

```text
Volume 45% | Trend 30% | Derivatives 15% | News 10%
```

Một lệnh STRONG còn phải có volume đồng hướng trên đủ khung thời gian và
`relative_volume` vượt ngưỡng. Phe volume nào mạnh thì hệ thống chỉ tìm lệnh
theo phe đó.

Sau vòng shortlist, Binance USD-M public endpoint
`/futures/data/takerlongshortRatio` được gọi cho riêng các ứng viên để lấy
`buyVol`/`sellVol` thật trong các cửa sổ 15m gần nhất. Nếu proxy OHLCV báo LONG
nhưng taker sell đang áp đảo rõ, setup bị chặn (SHORT áp dụng ngược lại). Với
sàn khác hoặc khi endpoint tạm lỗi, hệ thống fallback về proxy OHLCV.

Entry không lấy giá hiện tại. `predictor_model.py` gom các mức POC/HVN/Value
Area, VWAP, EMA20/50, Kijun và mức breakout cũ thành cụm hợp lưu, rồi chấm
`Entry score` và dựng **vùng Entry low → high** để chờ hồi/retest. Nếu giá chưa
về vùng, trạng thái là `WAIT_RETEST` và thông báo nhắc không market-chase.

Vòng shortlist mặc định xét tối đa **24** ứng viên và xuất tối đa **10** setup
A/B. Đây là mức trần, không phải quota: nếu không coin nào đạt gate volume,
thanh khoản và R:R thì bot vẫn không bịa thêm lệnh.

LONG và SHORT được chấm đối xứng. Nếu cả hai phía cùng có ứng viên đạt gate,
`DIRECTION_RESERVE_RATIO=0.35` giữ tối thiểu 35% slot shortlist/output cho mỗi
phía, tránh một rổ SHORT chiếm hết chỗ của LONG (hoặc ngược lại). Đây chỉ là
cân bằng **sau khi đã đạt chuẩn**: thị trường một chiều vẫn có thể chỉ xuất
LONG hoặc chỉ SHORT, bot không cố tạo lệnh ngược volume cho đủ hai màu.

### 6.6. Funding-aware entry, crowding và R:R sau phí

Funding không còn chỉ cộng/trừ một điểm derivatives chung. Với mỗi coin trong
shortlist, bot lấy đồng thời: rate live, lịch sử gần đây, giờ funding kế tiếp,
chu kỳ riêng của hợp đồng, cap/floor, mark price, index price và basis. Chu kỳ
không bị hard-code 8 giờ: bot dùng `fundingIntervalHours` của sàn (có thể là
1h/4h/8h trong điều kiện thị trường khác nhau).

Quy tắc dấu được áp dụng đối xứng:

- funding dương: LONG trả SHORT;
- funding âm: SHORT trả LONG;
- chỉ trả/nhận khi vị thế còn mở tại đúng thời điểm settlement.

Bot tính số kỳ nằm trong `FUNDING_EXPECTED_HOLD_HOURS`, rồi tính `R:R TP1 sau
funding`. Nếu phía định vào phải trả phí, midpoint limit được dịch về mép có
lợi **nhưng vẫn nằm trong vùng retest cấu trúc**; nếu là phía nhận, bot không
đuổi giá để săn funding. Gate A/B dùng R:R sau funding, vì vậy một SHORT có vẻ
đẹp nhưng phải trả funding âm cực lớn có thể bị loại.

Funding cực đoan được đọc như dấu hiệu vị thế quá đông, kết hợp với OI,
mark/index basis và volume/taker flow để đánh giá nguy cơ squeeze. Nó không tự
đảo LONG/SHORT: funding âm chỉ hỗ trợ luận điểm LONG khi volume cũng chuyển
theo LONG; nếu seller vẫn kiểm soát, bot không bắt đáy chỉ vì SHORT đang trả.

### 6.7. Hai lớp thanh khoản: Volume Profile và Order Book

Thay vì chỉ dùng ATR cố định, `volume_profile.py` xây dựng **Volume
Profile** từ dữ liệu nến (khung 1h + 4h) để tìm:

- **POC (Point of Control)**: mức giá có khối lượng giao dịch nhiều nhất
- **Value Area**: khoảng giá chứa ~70% tổng khối lượng
- **HVN (High Volume Node)**: vùng giá đã giao dịch nhiều — đóng vai trò
  hỗ trợ/kháng cự thật sự (nhiều lệnh chờ/vị thế mở tại đó)
- **LVN (Low Volume Node)**: vùng giá ít giao dịch — giá thường "lướt qua"
  nhanh vì ít lệnh cản (giống túi khí)

Nguyên lý "giá có xu hướng chạy theo thanh khoản" được áp dụng trực tiếp:
- **SL** đặt ngay ngoài vùng HVN hỗ trợ/kháng cự gần nhất — nếu vùng này
  thật sự bị phá vỡ, luận điểm giao dịch không còn đúng nữa (có cơ sở cấu
  trúc thị trường, không phải một con số ATR tuỳ ý).
- **TP1/TP2** nhắm tới vùng HVN tiếp theo theo hướng lời — nơi giá có xu
  hướng bị "hút" tới.

`liquidity_engine.py` bổ sung lớp thứ hai từ **order book live**: gom các
mức bid/ask gần nhau thành cluster, tính tổng notional, imbalance và tìm wall
lớn theo hướng có lời. Cụm đối ứng mạnh nhất có R:R hợp lệ được ghi thành
"nam châm thanh khoản" và có thể thay TP1. Order book chỉ chiếm 5% setup score
vì wall có thể bị rút/spoof; volume đã khớp vẫn là trục chính.

Đây không phải liquidation heatmap: Volume Profile là thanh khoản lịch sử đã
khớp, còn order book là lệnh chờ hiện tại. README và thông báo phân biệt rõ hai
loại để tránh tạo cảm giác chính xác giả.

ATR vẫn được giữ làm **sàn an toàn**: nếu vùng HVN tìm được quá gần (dễ
nhiễu, < 0.5×ATR), quá xa (risk quá lớn, > 3×ATR), hoặc không đạt R:R tối
thiểu, hệ thống tự động rơi về ATR cho đúng mức đó. Báo cáo hiển thị rõ
mỗi mức dùng phương pháp nào: 🎯 = theo vùng thanh khoản, 📏 = theo ATR.

### 6.8. Scalping — "Triple Screen Trading System" của Alexander Elder

Module `scalp_engine.py` triển khai một trong những phương pháp đa khung
thời gian kinh điển nhất trong giới trading chuyên nghiệp (trích từ sách
*Trading for a Living* của Alexander Elder), kết hợp thêm biến thể RSI-2
cực ngắn của Larry Connors (*Short Term Trading Strategies That Work*) —
đúng tinh thần "phong cách chuyên gia hàng đầu":

- **Màn hình 1 — TIDE (con nước)**: khung **1h** (tái dùng dữ liệu đã có
  sẵn từ ta_engine, không tính lại) xác định hướng giao dịch CHỦ ĐẠO. Chỉ
  giao dịch THEO con nước — đây là nguyên tắc quan trọng nhất giúp tránh
  sai lầm phổ biến nhất của người mới: bắt dao rơi hoặc đuổi đỉnh.
- **Màn hình 2 — WAVE (con sóng)**: RSI(14) trên khung **15m** và **5m**
  tìm thời điểm giá đang "chỉnh" NGƯỢC hướng con nước — quá bán trong xu
  hướng tăng (cơ hội mua rẻ), quá mua trong xu hướng giảm (cơ hội bán đắt).
  Đây chính là câu trả lời trực tiếp cho câu hỏi *"khung nào đang quá mua
  hay quá bán"* — hệ thống trả về RSI của **cả 4 khung 1m/5m/15m/1h** trong
  mỗi báo cáo.
- **Màn hình 3 — RIPPLE (gợn sóng)**: RSI-2 (chuẩn Connors, cực nhạy) trên
  khung **1m** làm xác nhận cuối cùng, tinh chỉnh điểm kích hoạt lệnh.

Một tín hiệu scalp chỉ xuất hiện khi **CẢ 3 màn hình** đồng thuận — không
chỉ dựa vào 1 khung RSI đơn lẻ. SL/TP siết chặt hơn nhiều so với swing
(ATR khung 5m, R:R ~1.2, ưu tiên vùng thanh khoản micro nếu tìm được),
đúng bản chất scalping: nhiều lệnh nhỏ, thắng nhanh, không ôm lệnh dài.

**Hiệu năng**: hệ thống KHÔNG fetch 1m/5m cho toàn bộ vũ trụ coin (sẽ quá
tốn rate-limit khi đã mở rộng lên hàng trăm coin). Thay vào đó, vòng quét
scalp là **giai đoạn 2**, chỉ chạy cho tối đa `SCALP.max_tide_candidates`
(mặc định 30) coin có "con nước" 1h rõ ràng NHẤT từ vòng quét chính — đúng
tinh thần Triple Screen: chỉ tìm thời điểm vào lệnh SAU KHI đã xác định xu
hướng lớn đáng tin.

Tắt tính năng này (nếu không cần) bằng `SCALP_ENABLED=false` trong `.env`.

### 6.9. Vốn hóa thị trường, rủi ro pha loãng & long/short ratio

`market_data.py` fetch dữ liệu Market Cap, Fully Diluted Valuation (FDV),
nguồn cung lưu hành từ **CoinGecko Public API** (keyless, KHÔNG cần đăng
ký/API key) — 1 lần/chu kỳ (bulk, tối đa 500 coin/request), dùng lại cho
mọi coin, giống kiến trúc RSS đã có.

Hai cảnh báo rủi ro cấu trúc thị trường được tính tự động và **trừ điểm
trực tiếp vào Derivatives_Score** (không chỉ hiển thị suông):

- **⚠️ Rủi ro pha loãng (`dilution_risk`)**: khi `Market Cap / FDV < 40%`
  — nghĩa là phần lớn nguồn cung token VẪN CHƯA lưu hành (đang khoá cho
  đội ngũ/nhà đầu tư sớm/vesting). Đây là red-flag kinh điển: khi các đợt
  mở khoá diễn ra trong tương lai, nguồn cung mới đổ vào thị trường tạo
  áp lực bán — trả lời trực tiếp câu hỏi *"coin có đang bị đẩy giá lên cao
  rồi sẽ sớm rớt hay không"*.
- **⚠️ Nghi vấn pump (`pump_risk`)**: khi `Volume 24h / Market Cap > 50%`
  — khối lượng giao dịch bất thường so với quy mô vốn hóa, dấu hiệu có
  thể đang bị "bơm" trong thời gian ngắn.

Mỗi báo cáo hiển thị dòng cấu trúc thị trường đầy đủ, vd:
```
MC $45.00M | MC/FDV 8%⚠️ | Turnover 65%⚠️ | L/S 3.20 (nghiêng Long)
```
`L/S` là tỷ lệ Long/Short THỰC TẾ lấy trực tiếp từ Binance Futures Data
API cho từng coin (đã có sẵn từ trước, giờ hiển thị rõ ràng thay vì chỉ
ẩn trong Derivatives_Score tổng hợp).

### 6.10. News Monitor — cảnh báo tin breaking NHANH, độc lập chu kỳ quét chính

`news_monitor.py` chạy như một vòng lặp **SONG SONG, ĐỘC LẬP** với vòng
quét chính (mặc định 60 giây/chu kỳ), poll RSS mỗi **90 giây** để phát hiện
và cảnh báo tin breaking **NGAY LẬP TỨC**, không đợi
chu kỳ quét kế tiếp:

1. Theo dõi bài viết MỚI (chưa từng thấy) qua hash tiêu đề.
2. Quét catalyst — nếu đủ MẠNH (`NEWS_MONITOR.breaking_catalyst_threshold`,
   mặc định 15 điểm) mới coi là "breaking" (tránh spam tin nhỏ nhặt).
3. So khớp coin bị ảnh hưởng (tái dùng bảng bí danh tên coin).
4. Chạy phân tích NHẸ (chỉ 1h+15m, ưu tiên TỐC ĐỘ) để xác nhận xu hướng kỹ
   thuật có ủng hộ hướng tin hay không, rồi tính Entry/SL/TP.
5. Gửi cảnh báo `🚨 BREAKING NEWS` NGAY qua ntfy (priority cao nhất),
   kèm ghi rõ xu hướng kỹ thuật có đồng ý hay MÂU THUẪN với tin — để bạn
   tự cân nhắc thêm trước khi vào lệnh.

Có cơ chế **cooldown 30 phút/coin** (`NEWS_MONITOR.cooldown_seconds`) để
tránh spam nhiều cảnh báo cho cùng một sự kiện được nhiều nguồn đưa lại.
`news_monitor.py` dùng CHUNG `AsyncRateLimiter` với vòng quét chính (chia
sẻ `DataCollector`) để không vượt rate-limit tổng của sàn khi 2 vòng lặp
chạy cùng lúc.

Tắt tính năng này bằng `NEWS_MONITOR_ENABLED=false` trong `.env`.

### 6.11. Tin vĩ mô Mỹ (Fed) — chọn coin hưởng lợi nhất thay vì quét dàn trải

Tin vĩ mô (quyết định lãi suất Fed, phát biểu FOMC...) hiếm khi nhắc tên
altcoin cụ thể nhưng ảnh hưởng BTC và cả thị trường risk-asset rất mạnh.
Thay vì cố so khớp tin đó với từng coin (không hợp lý) hay cảnh báo tràn
lan cho TẤT CẢ coin, hệ thống làm đúng như bạn yêu cầu — **chọn ra những
đồng có lợi nhất**:

1. Nguồn tin: RSS **chính thức của Cục Dự trữ Liên bang (Fed)** —
   `federalreserve.gov/feeds/press_monetary.xml` (quyết định lãi suất),
   `press_all.xml` (thông cáo báo chí), `speeches.xml` (phát biểu) — hoàn
   toàn miễn phí, không bao giờ cần API key, ổn định tuyệt đối (nguồn
   chính phủ Mỹ, không như dịch vụ thương mại có thể đổi chính sách bất
   cứ lúc nào).
2. Quét từ khoá vĩ mô (`config.MACRO_CATALYST_KEYWORDS_*`): cắt/tăng lãi
   suất, dovish/hawkish, QE/QT, cảnh báo suy thoái...
3. Khi phát hiện catalyst đủ mạnh, hệ thống tính **TƯƠNG QUAN (correlation)**
   giữa BTC và toàn bộ coin đang theo dõi — dùng dữ liệu 1h **ĐÃ CÓ SẴN**
   từ chu kỳ quét chính gần nhất (KHÔNG fetch thêm, gần như tức thì).
4. Chỉ chọn **TOP-5 coin tương quan cao nhất** với BTC (`MACRO.top_k`) để
   cảnh báo — đây chính là "chọn đồng có lợi nhất thay vì quét quá nhiều".
   BTC luôn được cảnh báo trực tiếp (vì tin ảnh hưởng ngay tới nó).

Ví dụ cảnh báo:
```
🚨 TIN VĨ MÔ MỸ — SOL/USDT
Nguồn: Fed Monetary Policy
"Federal Reserve cuts interest rates by 50 basis points"
(Chọn tự động qua tương quan với BTC: r=0.87)
Đánh giá: 🟢 TÍCH CỰC (cuts interest rates)
Đề xuất: LONG
✅ Xu hướng kỹ thuật hiện tại ỦNG HỘ hướng tin này
```
Tắt bằng `MACRO_MONITOR_ENABLED=false` trong `.env`.

### 6.12. Dự đoán "giá có thể chạy tới đâu" — đo đạc kỹ thuật kinh điển

`price_projection.py` trả lời trực tiếp câu hỏi *"giá có thể chạy tới đâu,
dựa trên dữ liệu chart và nhịp độ thị trường"*, kết hợp 2 phương pháp đo
đạc kinh điển trong giới trading:

- **Đo sóng bằng nhau (Measured Move)**: độ rộng vùng dao động Donchian
  gần nhất (đã tính sẵn) được coi là "độ dài 1 con sóng" — chiếu tiếp một
  khoảng bằng vậy theo hướng xu hướng, theo nguyên lý cổ điển "sóng sau có
  xu hướng lặp lại độ dài sóng trước".
- **Fibonacci Extension**: chiếu các mức mở rộng kinh điển (127%, 162%,
  200%, 262%) của cùng vùng dao động đó — kỹ thuật dự đoán target phổ
  biến bậc nhất trong phân tích kỹ thuật.
- **"Nhịp độ thị trường"**: dùng ROC (tốc độ đổi giá) + ADX (sức mạnh xu
  hướng) đã có sẵn để đánh giá độ tin cậy — momentum mạnh/tăng tốc thì
  target xa có nhiều khả năng đạt được; momentum yếu/chậm lại thì cần
  thận trọng hơn.

Mỗi tín hiệu STRONG hiển thị thêm dòng dự đoán, vd:
```
📐 Dự đoán xa hơn: Đo sóng 210.0000 | Fib 162% 225.5000 | Fib 262% 250.5000 | Độ tin cậy: cao 🔥
```
**Lưu ý**: đây là ước lượng dựa trên phương pháp đo đạc kỹ thuật kinh
điển, KHÔNG phải đảm bảo — dùng để tham khảo bối cảnh thêm bên cạnh
TP1/TP2 (vốn đã tính theo Volume Profile/ATR), không thay thế chúng.

## 7. Retry và chống mất tín hiệu

Khi `NTFY_ENABLED=true`, `NtfyNotifier` có:

- timeout mặc định 10 giây;
- tối đa 3 lần retry sau lần gửi đầu;
- backoff 1s → 2s → 4s → tối đa 8s;
- retry các lỗi tạm thời như 408/425/429/5xx;
- không retry lỗi cấu hình/auth 4xx không phù hợp;
- tự chia message nếu vượt giới hạn kích thước;
- khóa chuỗi gửi để breaking news không chen giữa thông báo 1 → 2 → 3+;
- nếu một bước gửi thất bại thì dừng chuỗi, tránh xuất hiện thông báo số 2
  mà thiếu thông báo số 1.

## 8. Free tier và giới hạn

ntfy.sh hiện cho phép sử dụng miễn phí không cần tạo tài khoản. Dịch vụ có
rate limit; vì scanner chỉ gửi một báo cáo mỗi chu kỳ nên mức sử dụng thông
thường thấp hơn rất nhiều so với giới hạn này.

Nếu gặp HTTP 429 hoặc không muốn gửi ra app, đặt `NTFY_ENABLED=false` rồi
khởi động lại `main.py`. Bot sẽ không tạo request ntfy và cũng không chạy vòng
retry; việc thu thập dữ liệu, paper lifecycle và học máy không bị ảnh hưởng.

## 9. Giữ webhook JSON

Nếu sau này bạn muốn đẩy dữ liệu đồng thời sang một hệ thống khác, lớp
`WebhookNotifier` vẫn còn trong `notifier.py`. Luồng mặc định hiện tại chỉ dùng
ntfy để bỏ hẳn Telegram.

## 10. Bảo mật

Không commit `.env` thật lên git. Không đăng `NTFY_TOPIC` lên nơi công khai.
Nếu cần kiểm soát truy cập mạnh hơn, có thể dùng tài khoản/token của ntfy hoặc
self-host một ntfy server riêng.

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

Lịch sử phiên bản: [V3](V3_HISTORY.md) và [V4](docs/changelog/README.md).

Vòng đời nghiên cứu: [LAB_LIFECYCLE](docs/LAB_LIFECYCLE.md). Sáu report lab có
`lifecycle.status` (active/rejected/retired), tách biệt kết quả đánh giá `status`
hiện có. Lệnh `learning_cli.py lab-lifecycle --lab ID --scope SCOPE` đọc nhãn;
ghi quyết định cần lý do, tham chiếu review và revision hiện tại. Đây là review
thủ công, không tự chứng minh CI, tắt scheduler hoặc mở lại holdout. Bản nâng cấp
không reject/retire lab nào trên DB vận hành.

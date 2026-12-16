# Tín hiệu và phương pháp phân tích

[Mục lục](../README.md) · [Cài đặt](START.md) · [Tín hiệu](SIGNALS.md) · [Học và kiểm định](LEARNING.md)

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

`market/sentiment.py` quét trực tiếp **RSS công khai** của các trang tin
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

Thay vì chỉ dùng ATR cố định, `market/volume_profile.py` xây dựng **Volume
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

`market/liquidity.py` bổ sung lớp thứ hai từ **order book live**: gom các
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

Module `scanner/scalp_engine.py` triển khai một trong những phương pháp đa khung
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

`market/capitalization.py` fetch dữ liệu Market Cap, Fully Diluted Valuation (FDV),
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

`market/news.py` chạy như một vòng lặp **SONG SONG, ĐỘC LẬP** với vòng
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
`market/news.py` dùng CHUNG `AsyncRateLimiter` với vòng quét chính (chia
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

`market/projection.py` trả lời trực tiếp câu hỏi *"giá có thể chạy tới đâu,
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

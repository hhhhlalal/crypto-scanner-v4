# Binance Futures Demo: đo khớp và chẩn đoán baseline

Đây là công cụ nghiên cứu một lần trên máy đám mây, không phải bot đang giao dịch.
Không có live, không đặt lệnh vào bộ khớp, không DCA, không lịch định kỳ.
Trong giai đoạn này cả CLI và hàm `signed_test_order` đều từ chối ký/gửi;
lớp HTTP chỉ cho GET ba đường dẫn công khai trên đúng `https://demo-fapi.binance.com`
và không theo redirect. POST, kể cả `/order/test`, bị chặn trước socket.
Scanner hiện hữu có thể đọc **dữ liệu thị trường công khai production** khi bỏ
`--fixture`; transport nghiên cứu không thể gửi lệnh production. Không cài khóa
production và không gửi bất kỳ khóa nào qua chat.

Python 3.10+, phần công cụ dùng thư viện chuẩn. Replay tái sử dụng
`learning/trade_lifecycle.py` của repo để xác nhận nến retest: nến đóng đúng hướng,
nằm trong vùng và lấy lại midpoint; expiry 8 nến, confirmation tối đa 2 nến.
Không sửa module lifecycle, SL/TP của plan, partial/BE hoặc time-stop mặc định.

```bash
python -m unittest discover -s futures_demo/tests -v
python -m futures_demo.binance_preview --fixture --symbol BTCUSDT
python -m futures_demo.execution_study capture --symbol ETHUSDT --samples 3 --output /tmp/demo-quotes-new.jsonl
python -m futures_demo.baseline_report --ledger futures_demo/reports/baseline_10_reference.csv
python -m futures_demo.execution_study replay --events futures_demo/examples/mechanics.jsonl
python -m futures_demo.execution_study compare --events futures_demo/examples/mechanics.jsonl
```

Fixture và `examples/mechanics.jsonl` chỉ kiểm tra cơ chế; không phải tín hiệu,
lệnh sàn hoặc bằng chứng lợi nhuận. Capture chỉ thu quote, không sinh setup.
File output phải mới; công cụ không ghi đè, không tự chạy lại khi mất phản hồi.
Các snapshot `reports/` ghi đúng điều đã quan sát, xem checkpoint để biết giới hạn.

## Đo ngay sau retest

```bash
python -m futures_demo.execution_study measure --setup /path/confirmed-plan-snapshot.json --output /tmp/one-setup-new.jsonl
```

Input là một event `setup` theo schema ví dụ, chứa plan gốc và danh sách nến
đã đóng kể từ tạo setup. Công cụ kiểm tra confirmation bằng lifecycle gốc,
đọc tick/lot/minimum hiện tại từ Demo, rồi lấy bid/ask đầu tiên sau khi nhận
snapshot. Output có setup, rules và quote để replay; đây vẫn chỉ là mô phỏng
một entry. Entry point opt-in `scanner_recorder` ở dưới nối scanner và native paper lifecycle;
quote entry khác native entry vẫn cần exit/funding cùng nguồn để chấm net PnL.
Không dựng nến/signal giả để tính thành tích của chiến lược.

Quote lưu `event_ms`, `sent_ms`, `received_ms`, `request_rtt_ms`, `event_age_ms`,
`bid`, `ask`, `bid_qty`, `ask_qty`, `update_id`, nguồn Demo. Event age chịu ảnh hưởng
đồng hồ máy/sàn; RTT HTTP không phải one-way latency hay thời gian khớp lệnh.
Độ trễ từ đóng nến và từ lúc nhận snapshot đến quote được ghi riêng khi replay.

## Schema replay và giới hạn

JSONL giữ nguyên **thứ tự nhận**, không sort theo timestamp sàn. Manifest đầu tiên
có `type=dataset`, `dataset_id`, `policy_id=demo-execution-net-rr-v1`, partition,
`unused_for_threshold_selection`, `funding_complete`. Xem ví dụ để biết tên field.

- `setup`: `id`, BTCUSDT/ETHUSDT, `created_ms`, `received_ms`, `expires_ms`,
  `interval_ms`, `bars` OHLC với `event_time_ms` là lúc mở nến, plan gốc và rules
  đã snapshot tại thời điểm quyết định; `funding_reserve_pct` là dự phòng biết
  lúc đó, không được lấy funding tương lai. Nến tương lai/gap bị từ chối.
- Setup chưa xác nhận vẫn nằm trong mẫu số và giữ slot pending. Gửi thêm event
  `candle` với `setup_id`, `received_ms`, `bar` OHLC đã đóng để cập nhật confirmation;
  chưa confirm thì không fill, hết hạn vẫn tính 0 PnL vào net/setup.
- `quote`: dùng quote hợp lệ đầu tiên nhận sau setup và confirmation. Quote trước
  tín hiệu, cũ hơn 2 giây, timestamp tương lai, lặp hoặc đảo update ID bị loại.
  Entry LONG lấy ask, SHORT lấy bid, thêm giả định trượt giá và làm tròn tick
  bất lợi. Quote đầu tiên hợp lệ ngoài vùng/không đạt sizing thì bỏ setup;
  không chọn quote tương lai đẹp hơn. Không giả sử khớp tại close confirmation.
- Khối lượng làm tròn lot xuống; vốn tham chiếu 100 USDT, dự toán rủi ro
  `min(1 USDT, 1% equity)` gồm phí, slippage và funding reserve, notional tối đa
  100 USDT. Nếu minimum buộc vượt ngân sách thì bỏ. Chỉ một setup pending/open
  BTC/ETH, long hoặc short. Không tái nạp entry. Không đảm bảo stop khi gap.
- Khớp replay bị giới hạn ở lượng top-of-book nhìn thấy, phần dư hủy trong
  mô hình; đây là **proxy**, không xác nhận queue priority/thanh khoản còn tồn tại
  khi lệnh đến sàn. Không coi giá/qty này là fill sàn. Khớp một phần nhỏ hơn
  minimum có thể xảy ra trong mô hình, không có lệnh mới làm tròn lên.
- `exit`: đầu ra đã đóng băng từ lifecycle gốc, với `policy_id=confirmed-partial-v1`,
  `setup_id`, `price`, `event_ms`, `received_ms`, `fraction` của lượng entry ban đầu,
  `reason`. Ghi từng partial rồi phần còn lại; không nhập lại outcome của entry
  khác nếu entry đó làm thay đổi đường exit. Công cụ không tự tạo exit/time-stop
  từ nến tương lai, và không xác minh độc lập nguồn exit. Giá exit chịu slippage
  và tick bất lợi; phí 6 bps mỗi phía là giả định, không phải fee tier tài khoản.
  Phân số partial trong ledger là hạch toán, chưa mô phỏng mọi quy tắc lot lệnh thoát.
- `funding`: `symbol`, settlement `event_ms`, `received_ms`, `mark_price`, `rate`
  dạng thập phân (0.0001 = 1 bps). Tính đúng dấu long/short trên lượng còn lại,
  không thu trên phần đã thoát. Thiếu funding thì PnL chưa hoàn chỉnh; đến trễ
  qua biên fill/partial/close thì dừng và yêu cầu đối soát, không âm thầm bỏ.

Báo cáo có net PnL/setup (gồm cả setup bị bỏ), fill rate, số đóng/mở/pending,
drawdown tiền đã hạch toán và drawdown mark-to-market tại những quote có quan sát.
Không có quote liên tục thì không thể coi drawdown quan sát là cực đại thực tế.
Không dùng điểm số chưa đủ exit/funding để chấp nhận bản sửa.

## Một đối chứng, mặc định tắt

Bộ lọc duy nhất bỏ setup có reward/risk đến TP1 sau phí, slippage và funding dự
phòng **dưới 1.0**, tính tại opening quote; threshold khai báo trước, không tối ưu
trong công cụ. `replay` mặc định tắt, `compare` chạy baseline/bộ lọc trên cùng
bytes đầu vào ở 2 và 5 bps mỗi chiều. Ghi SHA-256, policy và từng setup.
Manifest holdout phải xác nhận chưa dùng chọn ngưỡng; đó là khai báo của đầu vào,
không phải bằng chứng độc lập. Dataset có sẵn 10 lệnh chỉ dùng chẩn đoán.
Không tự adopt bộ lọc, không thay cấu hình bot. Chưa có holdout phù hợp thì lưu
checkpoint. Mốc 30–50 lệnh chỉ đánh giá sơ bộ; mục tiêu 9/10 cần cửa sổ xác minh
khác và vẫn có độ bất định, không phải đảm bảo lợi nhuận.

## Nhập báo cáo khớp Demo có sẵn

```bash
python -m futures_demo.execution_study audit-fills --events /path/sanitized-demo-executions.jsonl
```

Mỗi dòng có `source` đúng host Demo, `received_ms`, Binance `ORDER_TRADE_UPDATE`
và object `o` của TRADE (`s/i/t/S/T/l/L/q/z/n/N`). Không cần khóa để đọc file.
Công cụ hạch toán last/cumulative qty, average fill price, partial/full, phí
USDT và event-to-receive age; dedupe theo symbol/order/trade ID. Thiếu fill,
cumulative lệch, duplicate mâu thuẫn hoặc phí khác USDT chưa có tỷ giá sẽ dừng.
Đây chỉ là nhập báo cáo được gắn nhãn Demo; chưa kiểm chứng nguồn bằng tài khoản,
chưa đối soát restart/order state hay ghép entry/exit để báo PnL sàn.

Còn thiếu trước mọi thử nghiệm ký lệnh: phương thức cấp Demo credentials an toàn
vào secret store của runtime, kiểm tra quyền/tài khoản Demo, SL/TP phía sàn,
chống trùng/reconcile khi mất phản hồi và restart. Không yêu cầu gửi khóa qua chat.

## Vòng 2: nối scanner / paper lifecycle (opt-in)

```bash
# Mặc định tắt: không khởi tạo scanner, DB hoặc kết nối mạng
python -m futures_demo.scanner_recorder
# Một lần chạy foreground hữu hạn, thư mục hoàn toàn mới
python -m futures_demo.scanner_recorder --record --symbols BTCUSDT ETHUSDT --output /tmp/demo-research-new --timeout-seconds 150
# Lần chạy hữu hạn tiếp theo: xác minh hash/contract trước khi tiếp tục đúng DB/tape
python -m futures_demo.scanner_recorder --record --resume --symbols BTCUSDT ETHUSDT --output /tmp/demo-research-new --timeout-seconds 150
python -m futures_demo.execution_study replay --events /tmp/demo-research-new/arrival.jsonl
```

Không tự khởi động entry point này từ `main.py`. Tối đa 3 chu kỳ/lần gọi,
interval 1–60 giây, timeout scan 5–180 giây; mặc định 1 chu kỳ. Không có daemon,
service hay lịch mới. Resume không ghi đè, không reset mẫu số, kiểm tra checksum,
contract và DB riêng, không theo symlink tới DB khác. Nó không tái tạo quote đã
bỏ lỡ giữa hai lần chạy; receipt thiếu dữ liệu vẫn giữ lỗi cũ để đối soát.

Scanner dùng `public_only=True`, không chuyển exchange credentials vào CCXT,
tắt learning/AI/push/scalp worker, không gọi nguồn tin tức hoặc market-cap ngoài
Binance. Context ngoài thị trường để neutral: đây là chế độ quan sát public,
không được mô tả là tín hiệu đầy đủ của bot live. Collector public-only dùng proxy
mà môi trường đã cấu hình; chế độ scanner mặc định giữ nguyên. HTTP GET Demo
có timeout 30 giây, redirect và mọi POST vẫn bị chặn.

Database `paper.db` thuộc thư mục nghiên cứu. Native portfolio allocation tắt;
ledger replay riêng chịu giới hạn 100 USDT, 1% và một setup active. Recorder giữ
cả setup mà native tracker chặn và nến sau đó, nên baseline/filter có cùng mẫu số
và cơ hội quan sát. `scanner_cycle`, `paper_state`, `paper_event`,
`paper_funding_settlement`, `capture_gap` là bản ghi audit. Native paper entry,
partial/BE/TP2 và settlement production không tự biến thành exit/funding cho
entry Demo tại giá khác. Replay không ghép hai nguồn này để tạo lợi nhuận.

Quote vẫn được thu cho hai tài sản khi không có setup, chỉ để kiểm tra feed.
`clock_skew_ms` ở adapter mới là ước tính từ Demo `/time`, chịu ảnh hưởng RTT; nó không
được dùng để sửa lại timestamp Demo hoặc tự xác nhận one-way latency. Một chu kỳ
0 setup có thể kiểm tra được đường dữ liệu, nhưng không chứng minh khớp sau retest.

## Tái lập baseline lịch sử

```bash
python -m futures_demo.collect_history --output /tmp/usdm-baseline-data-new
python -m futures_demo.history_baseline --data /tmp/usdm-baseline-data-new --output /tmp/usdm-baseline-run-new --budget-seconds 900
# Nếu hết budget: giữ nguyên corpus/source/runtime và tiếp tục từ cursor
python -m futures_demo.history_baseline --data /tmp/usdm-baseline-data-new --output /tmp/usdm-baseline-run-new --budget-seconds 600 --resume
```

Downloader chỉ GET `/fapi/v1/klines` và `/fapi/v1/fundingRate` cho BTCUSDT/ETHUSDT,
không đọc khóa, không cho host override, signature hoặc order path; không theo
redirect. Cửa sổ khóa: signal 17/04–04/12/2026 UTC, cutoff 05/12 00:00 UTC, thêm
240 nến warmup cho từng khung 15m/1h/4h/1d. Mỗi giờ tính lại bằng TA/scorer gốc,
rule-only, `volume-first-retest-v2` / `confirmed-partial-v1`. Input nến chỉ đóng
trước signal, funding feature chỉ từ settlement đã biết, rate tương lai chỉ
được dùng tính PnL sau đó. Trong phiên này nguồn trực tiếp có lúc timeout;
connector Binance public đã cung cấp đủ corpus. Dataset manifest giữ request
parameters và hash, QA giữ cả hash số liệu để so khi metadata transport khác nhau.

Mô hình dùng next-bar **open proxy**, phí 6 bps và slippage 2 bps mỗi chiều,
không có bid/ask lịch sử. Một setup active, không DCA, risk dự kiến
`min(1 USDT, 1% equity)`, notional tối đa 100 USDT. Historical tick/lot/minimum
không có snapshot nên quantity là proxy hạch toán, chưa xác minh điều kiện sàn.
Giá/qty partial và thứ tự funding trong nến thoát dùng giả định bảo thủ đã ghi
trong từng lệnh. Native SL/TP/partial/BE/time-stop giữ nguyên, TP2 chỉ là mức
tham chiếu; terminal target của policy hiện tại là `take_profit_1`.

Đây là tái dựng **cửa sổ tham chiếu đã dùng**, không phải holdout/forward và không
được dùng để chấp nhận bộ lọc. Xem [checkpoint vòng 2](reports/ROUND2_CHECKPOINT.md).

## Phiên forward hữu hạn, không tạo service

```bash
python -m futures_demo.forward_session --record --minutes 120 --output /tmp/new-forward-window
# Chỉ tiếp tục cùng cửa sổ sau khi phiên trước dừng và cursor đã xác minh
python -m futures_demo.forward_session --record --resume --minutes 120 --output /tmp/new-forward-window
```

Mặc định tắt; mỗi lần gọi 25–120 phút foreground rồi đóng kết nối. BTC/ETH dùng
WebSocket bookTicker Demo cố định, handshake GET, không gửi POST hay payload
đặt lệnh. Scanner/paper vẫn ở chế độ public-only. Không tự thêm cron/service.

Protocol đăng ký trước khi thu: RR 1.0, baseline/filter ở 2 bps mỗi chiều, giữ
risk/single-entry/SL/TP/partial/BE/time-stop cũ. Chỉ chạy một cặp đối chứng nếu
có đầy đủ lifecycle và funding cùng entry; native paper state không thay thế
Demo exit. Quote-path có gap không được tính thành closed trade hợp lệ.
Khoảng >2 giây không có cập nhật được đánh dấu bảo thủ; không mặc định coi mọi
khoảng đó là mất kết nối, cũng không dùng nến để lấp quote bị thiếu.

`session-*.json` ghi cửa sổ mới theo thời gian, `forward_checkpoint.json` ghi
cursor byte/hash và trạng thái feed, `forward_summary.json` ghi số thật và lý
do không chạy đối chứng nếu thiếu dữ liệu. Resume giữ lịch sử và ghi gap giữa
hai phiên, không biến chúng thành một chuỗi liên tục. Giữ raw tape/DB tại output;
không push log lặp lại từ mỗi phiên lên repo.

Khóa `flock` theo checkout chặn hai phiên thu chồng nhau dù output khác nhau;
kernel nhả khóa nếu process chết. Budget đăng ký trước là tối đa 120 phút,
150.000 quote/segment và 48 MiB cho tape; dừng khi chạm giới hạn đầu tiên.
Checkpoint mỗi 30 giây. Một checkpoint `final=false` không đủ điều kiện học hoặc
resume: cần đối soát tape/receipt và trạng thái process sau lỗi, không xóa dấu gap.
Công cụ foreground này dành cho máy đám mây Linux; không khởi động từ `main.py`.

## Kiểm tra học realtime có điều kiện, candidate-only

```bash
# Dot gọi lệnh này trong lịch hiện có, sau khi phiên thu đã dừng.
# Lặp --session cho các cửa sổ forward đã final; cùng state-dir chống train trùng.
python learning_cli.py demo-realtime-check --state-dir /tmp/demo-realtime-state --session /tmp/new-forward-window --train-candidate
```

Lệnh không tạo lịch/service, không mở DB ứng dụng và không gọi coordinator tự
promote. `realtime.db` riêng giữ từng setup pending, unfilled/expired, closed và
lý do không đủ chất lượng. Quote thô không phải mẫu train. OHLCV lịch sử chỉ
warmup/kiểm tra cơ chế/benchmark riêng; không import vào ledger hoặc làm đủ quota.

Recorder đóng băng `score.ml_features` ngay lúc quyết định, cùng schema, thời điểm
feature có sẵn và cutoff nến. Không tái dựng feature bằng dữ liệu tương lai.
Giá trị thiếu giữ `null`/native missing. Nhãn chỉ đủ điều kiện khi đã terminal,
đường quote từ quyết định đến terminal đủ coverage và funding đã đối soát nếu
có vị thế; native candle-paper state không tự thành exit của entry Demo khác.
Setup hết hạn không fill có PnL 0 và vẫn nằm trong mẫu số. Mẫu thiếu snapshot,
quote-path hoặc funding vẫn được lưu với lý do, không biến thành nhãn train.

Gate giữ ít nhất 500 nhãn, 30 ngày, 100 nhãn mới và cooldown 24 giờ (cấu hình
cao hơn vẫn được giữ). Không có `--force`. Fingerprint bao gồm snapshot/nhãn,
protocol và gate; không chạy lại cùng một fingerprint. Thiếu LightGBM/XGBoost
hoặc sklearn thì báo trước khi claim train. Attempt thật được lưu trước khi fit;
lỗi runtime không tự train lặp cùng snapshot.

Train/validation/test chia 70/15/15 theo thời gian, purge theo horizon hiện hành
và thời điểm nhãn thực sự đã có; mỗi phần ít nhất 20 mẫu. Cửa sổ test đóng băng
trước fit, không tái dùng cửa sổ test đã thử. Pending/ineligible trong cohort test
chặn việc chấm thay vì bị bỏ khỏi mẫu số. Ensemble/calibration tái dùng trainer
hiện hành, ngưỡng meta cố định, không chọn bằng cửa sổ test này.

Kết quả backend chỉ là **candidate nghiên cứu**: screen matched-outcome báo net
USDT/setup, fill và realized drawdown trên cùng cohort gồm unfilled. Loại setup
có thể giải phóng slot cho setup khác, nên screen chưa thay thế replay danh mục
của hai nhánh trên quote-path mới. Chưa có adapter complete quote exit/funding
và mark-to-market drawdown thì `accepted_for_paper=false`, `promoted=false`.
Không tải model vào scanner, không thay SL/TP/tín hiệu và không bật lọc RR mới.
Passing mock/unit tests không xác nhận chất lượng model hay lợi nhuận.

## Vòng 5: lifecycle paper theo quote và funding có bằng chứng

Dùng sau khi `forward_session` đã dừng và cursor final/hash hợp lệ:

```bash
# Một lần GET public Demo BTC/ETH, tự thêm padding 15 giây mỗi đầu.
python -m futures_demo.execution_study capture-funding --start-ms 1796476843267 --end-ms 1796484043335 --output /tmp/demo-funding-new.json
python -m futures_demo.execution_study paper-replay --events research_runs/forward-realtime-20261205-round4/arrival.jsonl --funding /tmp/demo-funding-new.json
# Thiếu sidecar vẫn chạy audit; net PnL của vị thế chưa reconcile sẽ là null.
python -m futures_demo.execution_study paper-replay --events research_runs/forward-realtime-20261205-round4/arrival.jsonl
```

`paper-replay` là engine lifecycle mới, offline và research-only. Lệnh `replay`
cũ giữ cho audit fixture có exit khai báo; nó không tự tạo TP/SL từ quote và
không phải bằng chứng khớp hoàn chỉnh. Không tự thay summary/learning pipeline
bằng engine mới hoặc tải model từ output này.

Engine mới dùng xác nhận retest gốc; entry mua tại ask, bán tại bid, trượt giá
2 bps mỗi chiều và tick làm tròn bất lợi, phí giả định 6 bps mỗi fill. Risk
budget/lot/notional/single-entry giữ nguyên. Partial ở 0,8R, 50% qty hạ theo lot;
SL về actual entry sau 1R, có hiệu lực từ nến kế tiếp. Terminal TP là
`take_profit_1` của policy hiện tại; TP2 không tự trở thành lệnh thoát. Time-stop
12 nến/MFE <0,3R giữ nguyên; quote-clock sau mốc đóng nến hoặc candle đã đóng
chỉ chứng minh mốc thời gian, không cung cấp giá khớp. Exit luôn dùng bid (long)
hoặc ask (short) quan sát được; không dùng candle high/low/close để tặng fill.

Một quote chỉ cung cấp một lượng liquidity. Jump qua partial và TP terminal
chia các slice cùng giá quan sát được, không đếm lại size. Thiếu size giữ phần
còn lại pending; exit intent đã trigger không đợi một giá tương lai đẹp hơn.
Gap, stale/order lỗi hoặc thiếu dữ liệu giữ inventory/portfolio slot ở trạng
thái không xác định; không gán closed/PnL từ giá sau gap. Input arrival order
không được sort lại. Native candle-paper audit không thay entry Demo khác.

Fill paper giả định dispatch latency bằng 0 sau lúc nhận quote, không giả định
đã khớp ở timestamp book cũ. Giữ cả timestamp book/receive; interval bất định
này được cộng vào funding boundary gate. Đây là mô phỏng top-of-book, chưa
chứng minh queue, market impact, hidden liquidity, độ trễ order hay fill sàn.

Funding chỉ từ GET Demo `/fapi/v1/fundingRate` với symbol BTC/ETH, range hữu hạn,
limit 1000, pagination đủ và server-time đã qua cửa sổ. Không host override,
credential header, signature, POST hoặc redirect. Qty tại settlement, markPrice
và rate quyết định chi phí có dấu: long dương trả, short dương nhận. Mark/range
thiếu hoặc history mâu thuẫn => `net_usdt=null`, không mặc định funding 0. Empty
response chỉ là bằng chứng không có settlement trong đúng range đã truy vấn.

[FAQ Binance](https://www.binance.com/en/support/faq/detail/360033525031) nêu
transaction time có thể lệch khoảng 15 giây. Do public history không cho biết
thứ tự account fills/charges, engine chặn nhãn nếu entry/partial/exit nằm trong
±15 giây quanh funding, cộng uncertainty book→receive. Range proof phải phủ cả
padding. Test fixture tính danh nghĩa có marker riêng để kiểm tra phép toán;
không được dùng funding fixture trên tape realtime. Khi có cost nhưng thời điểm
transaction thật chưa biết, chỉ xuất DD theo fundingTime danh nghĩa; DD xác định
và `evaluation_complete` vẫn chưa đạt. Không dùng nó để chấp nhận ứng viên.

Funding đọc sau phiên chỉ dùng reconcile outcome; label availability giữ thời
điểm evidence đã nhận. Không dùng credit/cost chưa biết để size entry tiếp theo:
slot capital vẫn khóa sau close đến khi có proof quan sát được. Không có nhãn
hoặc train tự động từ CLI này. Xem [checkpoint vòng 5](reports/ROUND5_CHECKPOINT.md).


## Vòng 6: nguồn market-data Demo biệt lập cho recorder

`--record` của `scanner_recorder` / `forward_session` là opt-in cho nguồn Demo
mới. `ScannerCore()` mặc định và collector dùng ngoài recorder giữ nguyên.
Factory recorder inject `DemoPublicCollector`, không dựng CCXT collector rồi
đổi URL hoặc patch biến toàn cục. Mọi request của adapter chỉ là HTTPS GET đến
`https://demo-fapi.binance.com`, BTC/ETH, allowlist public và query hữu hạn;
không credentials/body/order, redirect, production fallback hay proxy override.

```bash
python -m futures_demo.scanner_recorder
# Smoke đúng một cycle, tối đa 90 giây scanner, output mới; không phải phiên 120 phút.
python -m futures_demo.scanner_recorder --record --output /tmp/demo-source-smoke-new --cycles 1 --timeout-seconds 90
```

Adapter thu đủ input trước scoring: bốn khung OHLCV, ticker, funding/mark/history,
OI history, long/short, taker flow và book. Dùng normalizer/quality gate hiện có.
Candle chỉ được đóng theo Demo cutoff **trước** request; nến đang mở không thành
input hợp lệ chỉ vì prefetch mất thời gian. Taker chỉ các interval đã đóng, rate
history không vượt cutoff, source timestamp phải là integer. Clock Demo lỗi
thì dừng, không fallback local. Thiếu input khiến toàn cohort không ready, không
thay bằng neutral/zero và không dùng cache cũ. Trong forward run, lỗi required
input dừng phiên sớm và lưu lý do, không lặp scan 120 phút với đầu vào thiếu.

Header/setup/cycle/receipt ghi `market_data_origin`/adapter version. Resume không
trộn nguồn cũ production/unassigned với nguồn Demo mới; không nối tape daily bị
ngắt trước đó. Giá trị financial policy/CONTRACT giữ nguyên, nhưng dữ liệu nguồn
khác nhau phải được nghiên cứu riêng. Đường import paper→training chưa được bật.

Smoke thực ngày 06/12 xác nhận chỉ gọi host Demo, nhưng ba route statistics
`openInterestHist`, `globalLongShortAccountRatio`, `takerlongshortRatio` trả body
không JSON (SHA-256 khớp literal `ok`) cho cả BTC/ETH. CLI exit 2 đúng fail-closed,
0 cycle được chấm; không được mô tả là bot quét xong mà không có tín hiệu.
Chưa chứng minh được full scanner cycle với dữ liệu Demo thật. Full cycle có
input đủ chỉ được kiểm thử qua fixture riêng, không phải nhãn thị trường.
Xem [checkpoint nguồn Demo](reports/ROUND6_DEMO_SOURCE.md).

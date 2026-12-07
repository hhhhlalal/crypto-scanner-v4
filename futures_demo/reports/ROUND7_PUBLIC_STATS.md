# Opt-in public statistics, 07/12/2026 UTC

Tiếp tục từ `8bd11145208b74317c6981dcd37c841279d6ed7d` trên nhánh
`demo/binance-futures-execution-study-20261205`. Phạm vi được duyệt mở thêm
đúng ba route thống kê public unsigned GET cho BTCUSDT/ETHUSDT. Quote khớp
paper, funding, OHLCV, ticker, premium, clock và depth vẫn chỉ từ Demo.

## Thay đổi

`scanner_recorder` và `forward_session` có `--public-stats` tắt mặc định.
Chỉ khi opt-in, ba path `/futures/data/openInterestHist`,
`/futures/data/globalLongShortAccountRatio`, `/futures/data/takerlongshortRatio`
được gọi tại exact origin `https://fapi.binance.com`. Query khóa ở symbol
BTC/ETH, period/limit lần lượt `5m/6`, `1h/1`, `15m/5`, cutoff `endTime` Demo
đã đóng băng. Các route còn lại giữ exact Demo. Không fallback giữa hai host.
Guard chặn port/host khác, extra/duplicate query, caller headers (kể cả
unredirected), credentials, body, POST, order/account và redirect. Không tạo
CCXT client, sửa transport/proxy hoặc scanner mặc định bên ngoài recorder.

Mỗi response thống kê ghi source timestamp, sent/received, response hash và
first-observed cho từng phiên bản row (timestamp + row hash). Đọc lại không
làm mới first-observed; revision mới có dấu riêng. Snapshot/setup/cycle lưu
provenance cohort. Availability là lúc thực nhận trước quyết định scanner,
không giả định dữ liệu đã sẵn có tại timestamp nến hay timestamp nguồn.
Taker chỉ chọn bucket đã đóng theo timestamp bắt đầu + 15 phút; OI/long-short
là timestamp kết thúc kỳ. OI tương lai so với cutoff bị chặn; gate tuổi OI
360,000 ms và book 2,000 ms giữ nguyên. Dataset v2 ghi statistics origin và
không resume/gộp profile Demo-only, profile opt-in hay tape v1 vào nhau.

Nguồn định nghĩa timestamp/route: [Binance Market Data REST API](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data).
Không thay ET/SL/TP/partial/BE/time-stop, 100 USDT, 1% planned risk,
1 slot/entry, long/short, caps và no DCA. Filter vẫn tắt.

## Kết quả runtime

Lệnh smoke qua đúng entry point:

```bash
.venv/bin/python -m futures_demo.scanner_recorder --record --public-stats --output research_runs/public-stats-scanner-smoke-20261207 --cycles 1 --timeout-seconds 90
.venv/bin/python -m futures_demo.stats_probe --public-stats --output research_runs/public-stats-boundary-20261207
```

Probe hữu hạn có 4 snapshot, đủ **6/6 cặp route/symbol**, tất cả HTTP 200 JSON.
Quanh biên 06:05 UTC, cutoff thực ở +3.678, +17.942, +33.501, +64.406 giây.
OI BTC/ETH đều có timestamp 06:05; first-observed sớm nhất của process probe
lần lượt +9.092 và +9.127 giây. Đây là **cận trên quan sát**, không phải độ trễ
công bố chính xác/SLA. Request dự kiến trước biên bị trễ qua biên; chưa có
snapshot cutoff trước biên để chặn cận dưới. Không đổi timestamp OI thành lúc
nhận. Đây chỉ kiểm tra feed, không replay giao dịch.

Smoke CLI đầu **exit 2 / incomplete_recording**, 0 cycle được chấm, 0 setup,
0 entry/fill/closed/nhãn. Cả sáu thống kê public trả JSON; các bước normalize
closed candles, funding history, OI, long-short và taker không báo lỗi. Cả BTC
và ETH bị chặn ở `Book source timestamp missing/stale`. REST depth RTT lần
lượt 6.158 và 6.805 giây; request clock cuối RTT 5.982 giây, sau nhóm book.
Không tuyên bố đã hoàn tất scan thật hay không có tín hiệu.

Cycle chẩn đoán source E/cutoff/age ở
`research_runs/public-stats-scanner-diagnostic-20261207` xác nhận tuổi book tại
cutoff: **BTC 12,700 ms, ETH 6,224 ms**, vượt 2,000 ms. Event→receive không hiệu
chỉnh clock chỉ 214/244 ms; phần chờ các request sau làm book già đi. Đây không
phải độ trễ khớp lệnh. Không giả vờ book đã fresh tại quyết định.

Đã sửa thứ tự thu: ticker/premium trước, rồi **hai depth 100 + clock cuối đồng
thời** trong batch concurrency 3; không giảm depth hoặc đổi bất cứ age gate nào.
Test đồng bộ barrier chứng minh clock và cả hai book cùng batch, không deadlock,
không chờ thêm một RTT clock sau book. Clock offset vẫn dùng chính RTT request
clock; chưa claim chính xác tuyệt đối hoặc cải thiện latency thực tế.

Retest đúng CLI sau sửa ở `research_runs/public-stats-concurrent-smoke-20261207`
**exit 2**, fail closed ngay preflight vì `URLError` tại ETH klines 1h/4h/1d,
funding history, OI, long-short và taker. Chưa tới batch book mới, chưa scoring.
Không retry từng route, đổi timeout/gate/transport, hoặc đổi host. Không lặp
smoke tiếp để săn một lần xanh. **Fix thứ tự thu mới chỉ được test cơ chế**;
chưa chứng minh full scanner thật đã chạy sau sửa.

Chi tiết ba cycle độc lập trong [receipt gọn](round7/public_stats_receipt.json).
Không gộp tape hay dùng chúng làm mẫu train.

**Chưa đạt smoke, vì vậy không bắt đầu phiên 120 phút**, không replay tape cũ,
không thêm lịch/service, không import nhãn và không train. Chưa có ET/TP1/
partial/TP/SL/BE/time-stop hoặc PnL mới đủ bằng chứng; PnL là chưa có để chấm,
không phải 0 USDT hiệu suất chiến lược. Không có khớp sàn hay lệnh gửi đi.

## Kiểm thử và checkpoint

```bash
.venv/bin/python -m unittest discover -s futures_demo/tests -q
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m compileall -q futures_demo scanner_core.py
.venv/bin/python -m futures_demo.scanner_recorder --public-stats
.venv/bin/python -m futures_demo.forward_session --public-stats
.venv/bin/python -m futures_demo.stats_probe
.venv/bin/python learning_cli.py demo-realtime-check --state-dir research_runs/realtime-learning-round4
```

**143 Demo tests + 75 regression gốc đạt**, compile đạt; default-off không
network/runtime trong sandbox read-only. Bao gồm đúng sáu cặp public,
origin/query/header guards, first-observed/revisions, stale/future OI không
nới gate, closed taker, runtime factory, profile/cross-resume, concurrent final book batch, chặn legacy
importer trộn cohort mới và probe checkpoint.
Full ScannerCore cycle đủ input vẫn chỉ xanh bằng fixture. Không gọi fixture
là dữ liệu forward. Chưa xác minh full pinned/multiplatform CI (môi trường
Linux/Python 3.12, NumPy 2.3.5), Windows hoặc systemd; không mở PR/merge main
để kích hoạt workflow. Một warning pytest plugin cũ, không lỗi test.

Readiness chỉ đọc store hiện có, không truyền `--session` hoặc train flag:
7 row realtime cũ, **0 terminal hợp lệ/500**, thiếu 500 nhãn, 0 nhãn mới/100,
0 ngày/30; thiếu LightGBM/XGBoost. Payload store hash không đổi:
`b88a28149d1497c23b88d5312ee786d239c253087f3be916124e6055a923db7c`
(SHA-256 của JSON mặc định các tuple id/snapshot_hash/payload sắp theo id).
Importer full quote-lifecycle TP/SL/funding vào store còn thiếu kiểm chứng
provenance/availability/dedupe. Legacy importer nay **từ chối** statistics origin
mới trước replay/ingest, thay vì lặng lẽ trộn nó vào store cũ. Không tự đếm
kết quả simulation thành nhãn sàn.
Historical OHLCV/fixtures không trộn vào train hay quota realtime.

Full receipts, requests, log, isolated paper DB và readiness ở workspace,
không push log ngày/raw tape/DB. Receipt gọn giữ hash của bằng chứng thực.
Không có phiên dài đang chạy trong lượt này.

## Blocker còn lại

Cần một lượt quét BTC/ETH đầy đủ qua CLI với nguồn ổn định. Lượt cuối gặp lỗi
transport/preflight ở bảy input ETH; không có bằng chứng cho phép gọi đó là lỗi
vĩnh viễn của endpoint, cũng không có bằng chứng batch book mới đã đạt. Đã gỡ
phần chờ clock sau depth bằng gom request độc lập, nhưng cần kiểm chứng runtime
sau này với gate hiện hành trước phiên dài. Demo depth **100 mức theo policy**
phải đủ tươi ở quyết định, giữ rõ timestamp/clock uncertainty. Không thay bằng best bid/ask của
bookTicker, giảm depth, nâng age gate hoặc dùng book production. Nếu bổ sung
WS diff-depth, cần snapshot bridge, sequence/gap/reconnect và đủ 100 mức trước
khi thử scan/cohort mới; đó là công việc tiếp theo, chưa được triển khai trong
thay đổi thống kê này. Sau full real BTC/ETH smoke đạt mới chạy phiên dài mới.
Không cần Thái gửi khóa hay mở máy.

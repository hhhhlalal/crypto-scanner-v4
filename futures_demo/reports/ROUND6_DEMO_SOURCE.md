# Nguồn market-data Demo riêng cho recorder

Adapter `DemoPublicCollector` khắc phục đường production ngoài ý muốn trong
factory recorder. Đây là opt-in qua `--record` của recorder/forward recorder;
`ScannerCore()` mặc định ngoài các công cụ này giữ collector và hành vi cũ.
Không thay công thức tín hiệu, ET/SL/TP/partial/BE/time-stop, capital/risk hoặc
learning quota. Không chạy lại phiên 120 phút, không dùng tape daily bị ngắt.

## Thiết kế và phạm vi

[Binance General Info](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info)
xác nhận REST Demo `https://demo-fapi.binance.com` và WS Demo
`wss://demo-fstream.binance.com`; tài liệu chỉ nói phần lớn endpoint có thể dùng
trên Demo, không bảo đảm mọi dữ liệu thống kê đều tồn tại.

- Factory inject collector mới vào `ScannerCore(public_only=True, ...)` trước
  khi tạo bất kỳ collector/exchange CCXT nào. Không đổi URL toàn cục hoặc patch
  helper production. Default scanner không truyền collector vẫn như trước.
- Adapter chỉ có allowlist HTTPS GET exact host Demo, hai symbol BTC/ETH, query
  hữu hạn, response <=4 MiB và concurrency 3. Không endpoint order/account,
  credentials/body/signature, redirect, production fallback hoặc proxy override.
- Prefetch nhóm history/static bắt buộc trước. Chỉ khi đủ mới lấy ticker,
  premium và book tươi rồi lấy cutoff Demo cuối. Thiếu route/input làm cả cohort
  không ready; không giữ score neutral, không lấy cache cũ để qua gate.
- OHLCV dùng `sanitize_closed_ohlcv` hiện hành, cutoff **trước** khi request:
  một forming candle không được biến thành input đóng chỉ vì chờ network lâu.
  Taker dùng `normalize_taker_flow`, chỉ interval đóng; OI dùng
  `normalize_oi_history`, giữ đơn vị và cửa sổ 5 phút; funding dùng parser gốc.
  Timestamps fractional/future/stale không được làm tròn hoặc thay bằng local.
- Funding interval phải có bằng chứng exchange/history; không tự điền 8 giờ.
  Adjustment metadata cap/floor vắng mặt trong response hợp lệ giữ `None` theo
  semantics parser gốc, không chế một giá trị cap/floor. Leverage không lấy từ
  private account API; reference budget/1%/notional cap và allocation-off giữ nguyên.
- Scoring vẫn qua pipeline TA/scorer native, preliminary rồi enrich/finalize.
  Collector chỉ cung cấp dữ liệu đã có trong cohort, không sửa định nghĩa tín hiệu.
- Header/setup/cycle/receipt ghi Demo market origin và adapter version. Cấm
  resume nguồn cũ production/unassigned vào cohort Demo. Financial CONTRACT
  không đổi; hai nguồn không phải cùng một dataset để gộp kết quả.
- Forward scan gặp lỗi required input sẽ dừng sớm, checkpoint cùng nguyên nhân;
  không lặp 120 phút với input thiếu rồi báo đó là kết quả không có tín hiệu.

## Smoke runtime thật — guard đúng, chưa có full source

Lệnh duy nhất dùng để probe scanner Demo trong lượt nâng cấp này:

```bash
.venv/bin/python -m futures_demo.scanner_recorder --record --output research_runs/demo-only-adapter-smoke-20261206 --cycles 1 --timeout-seconds 90
```

**CLI exit 2, `incomplete_recording`, 0 cycle được chấm.** Đây là fail-closed
đúng theo yêu cầu, không phải kết quả chiến lược không có setup.

Adapter audit có 19 request, tất cả source exact Demo. Ngoài ra recorder có
một GET exchangeInfo Demo để lấy rules qua wrapper cũ. JSON đã trả về cho time,
exchangeInfo, fundingInfo, bốn khung klines và funding history. Do preflight
thiếu dữ liệu, chưa chạy full quality/scoring trên những payload thật này.

Ba route sau, cho **cả BTCUSDT và ETHUSDT**, trả HTTP 200 nhưng body không JSON:

| Required input | Demo path | Runtime result |
|---|---|---|
| OI history/change | `/futures/data/openInterestHist` | JSONDecodeError |
| Long/short ratio | `/futures/data/globalLongShortAccountRatio` | JSONDecodeError |
| Taker flow | `/futures/data/takerlongshortRatio` | JSONDecodeError |

Cả sáu response có SHA-256
`2689367b205c16ce32ed4200942b8b8b1e262dfc70d9bc9fbc77c49699a4f1df`,
khớp literal `ok`. Không sử dụng placeholder đó làm input và không gọi host
khác. Không retry thêm. Vì đã thiếu input bắt buộc, nhánh ticker/premium/depth
trong adapter chưa được gọi thật; route/parser đó và full native scanner cycle
hiện chỉ được xác minh bằng fixture riêng.

[Bằng chứng runtime gọn](round6/demo_source_smoke_receipt.json) giữ path/query,
source, timestamp nhận và response hash. Full receipt/log/DB chỉ ở workspace.
Sau smoke chỉ chỉnh reporting fields, strict timestamp validation và đo offset
đúng RTT request clock; các nhánh ấy được test offline, không gọi thêm endpoint.
Không dùng receipt này như một tape forward đủ lifecycle hay nhãn train.

## Test

```bash
.venv/bin/python -m unittest discover -s futures_demo/tests -q
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m compileall -q futures_demo scanner_core.py
.venv/bin/python -m futures_demo.scanner_recorder
```

**131 Demo tests + 75 regression gốc đạt.** Bao gồm exact origin/port/path/query,
GET-only, credential/body/signature/redirect blocking trước socket, không retry,
required-input failure, future/fractional timestamps, forming-candle exclusion,
closed taker intervals, đúng OI units, không local-clock fallback, không dùng
snapshot cũ sau lỗi, RTT clock estimate, factory không dựng collector production,
default scanner không đổi, không resume trộn nguồn. Full ScannerCore cycle với
input đủ được test bằng fixture và chấm 2 symbol; không gọi đó là dữ liệu thật.
Default-off CLI xác minh trong sandbox read-only. Không claim cải thiện latency.

Runtime Linux/Python 3.12, NumPy 2.3.5; chưa xác nhận full pinned CI, Windows,
Python 3.10/3.13 hoặc systemd. Không mở PR/merge main để kích hoạt CI.

## Phần còn thiếu

Nguồn Demo phải cung cấp OI/long-short/taker aggregates hợp lệ với timestamp,
đơn vị và độ phủ đúng định nghĩa hiện hành trước khi full scanner được coi là
hoạt động. Smoke không chứng minh các route đó vĩnh viễn không được hỗ trợ;
chỉ chứng minh payload hiện tại không dùng được. Không tự suy ra từ OHLCV, đổi
feature/gate hoặc chuyển production để che đầu vào thiếu.

Chưa có phiên 120 phút mới, ET/SL/TP/PnL mới, train hay model promotion. Tape
daily bị ngắt giữ nguyên, chưa final và không được đưa vào train. Baseline
100 USDT, max 1% planned risk, một slot/entry, long-short và không DCA giữ nguyên.
Không credentials, lệnh ký, vốn thật, mua credits hoặc service/schedule mới.

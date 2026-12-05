# Vòng 2 — bridge an toàn và baseline lịch sử

Nền: `b9e548647d6c94cf0897a584e02989d0834fc0c5`, cùng nhánh
`demo/binance-futures-execution-study-20261205`. Không mở PR, merge main,
bật live, gửi signed request hoặc lệnh vào bộ khớp. Không thêm service/lịch.

## Đã hoàn thành

- Entry point `scanner_recorder` mặc định tắt; opt-in chạy foreground hữu hạn,
  DB/tape riêng, public-only và neutral external context. Khởi tạo và resume
  kiểm tra hash/contract, giữ nguyên mẫu số và dedupe event/settlement.
- Lưu plan gốc, nến sau setup, native paper state/event (partial/BE/TP2),
  settlement native và quote Demo. Giữ cả setup native tracker chặn và nến
  tương lai của nó cho hai arm; không tự ghép exit paper với entry Demo khác giá.
- Sửa public-only collector dùng proxy đã cấu hình. Mặc định scanner/collector
  không đổi. Tắt learning, AI, notifications và nguồn context ngoài Binance ở
  entry point nghiên cứu. Không tăng leverage, không DCA, không đổi SL/TP/time-stop.
- Downloader và runner baseline tái lập được: production chỉ GET nến/funding,
  Demo chỉ GET metadata/time/bookTicker; không cho order/signature/redirect.

## Test và smoke thực tế

**51 tests Demo/adapter/history đạt; 75 regression gốc đạt; compile đạt.**
Log đầy đủ tại `round2/demo_adapter_tests.txt` và `original_regression_tests.txt`.
Test dùng scanner provider/quote mock khi dựng đường partial→BE; tracker,
SQLite, lifecycle và sổ event là implementation thật. Import fill sàn chỉ có
mock, chưa kiểm chứng bằng tài khoản Demo.

CLI thật (khởi tạo rồi resume cùng tape/DB) đạt 2 chu kỳ; mỗi chu kỳ quét được
BTC và ETH, tổng **0 setup, 4 quote Demo thật, 0 fill/lệnh đóng độc lập**.
Receipt `recorded`, không lỗi; xem `scanner_receipt.json`, `scanner_arrival.jsonl`
và `scanner_smoke.log`. Quote lúc không có setup chỉ kiểm tra feed, chưa phải
đo khớp sau retest. Native paper không được tự biến thành fill sàn.

Ban đầu raw HTTP timeout và CCXT không dùng proxy môi trường; sau sửa scoped
public-only, smoke đã xanh. Clock-skew được ghi là ước tính chịu ảnh hưởng RTT,
không sửa timestamp để ép quote hợp lệ. Hai GET nhỏ qua helper downloader
(klines/funding) cũng đạt; toàn corpus lấy qua connector Binance public.

Python 3.12.16, pandas 2.2.3, pandas-ta-classic 0.3.54, NumPy **2.3.5**,
CCXT 4.5.96. Đây không phải kiểm chứng full pinned CI (repo pin NumPy 2.2.6),
Windows hoặc Python 3.10/3.13. Không thay requirements. Workflow hiện chỉ chạy
main/PR; không sửa trigger hoặc mở PR để chạy CI.

## Baseline lịch sử đã chạy hết

Nguồn: public USDⓈ-M BTCUSDT/ETHUSDT, **60.848 nến** và **717 settlement/mỗi tài sản**.
Các khung 15m/1h/4h/1d có 240 nến warmup riêng; chỉ nến đã đóng, quét mỗi giờ.
Signal từ 17/04 đến hết 04/12/2026 UTC, data cutoff 05/12 00:00 UTC.
Versions: `volume-first-retest-v2` / `confirmed-partial-v1`, rule-only,
phí 6 bps, trượt giá 2 bps mỗi chiều, một setup pending/open, không DCA,
100 USDT, risk dự kiến min(1 USDT, 1% equity), notional cap 100 USDT.

| Chỉ tiêu | Kết quả |
|---|---:|
| Lượt đánh giá symbol-hour | 11.136 |
| Setup | 234 |
| Fill / lệnh đóng proxy | 10 / 10 |
| Chưa fill tại cutoff | 224, gồm 1 WAIT_ENTRY còn chờ |
| Busy / no fill expired / no confirmation expired | 116 / 61 / 46 |
| Net PnL đã chốt | +0,92271641 USDT |
| Equity đã chốt | 100,92271641 USDT |
| Net PnL / mọi setup | +0,00394323 USDT |
| Fill rate | 4,273504% |
| Drawdown đã chốt | 1,766363% |
| Risk dự kiến lớn nhất | 0,99999981 USDT |

Toàn bộ 10 lệnh đóng cũng là 10 lệnh mới nhất trong cửa sổ: **6 dương / 4 âm**,
3 terminal TP1, 1 partial rồi BE, 2 SL, 2 time-stop, 2 hết horizon sau partial.
Không đếm partial thành một lệnh thắng khác. **Chưa đạt mục tiêu 9/10**, giới hạn
1 lệnh lỗ do SL, 5 TP hoặc 2 partial→BE. TP2 là plan tham chiếu; policy gốc dùng
`take_profit_1` làm terminal target, partial riêng tại 0.8R.

`round2/latest_10_proxy.csv` có ET raw opening/entry proxy, SL/TP1/TP2,
partial/BE, giá thoát và gross/cost/funding/net. JSON có settlement và kết quả 10 lệnh; `setup_decisions.csv` giữ **tất cả 234
setup**. Checkpoint đầy đủ giữ trên cloud để resume, không đổi mẫu để đủ lệnh.

Đây là **OHLCV opening-price proxy**, không phải bid/ask lịch sử hoặc giá khớp
sàn. Historical tick/lot/minimum chưa có snapshot; quantity là hạch toán
continuous proxy, không xác nhận hợp lệ trên sàn. Settlement có mark price,
nhưng thứ tự partial/exit trong nến không biết: dùng giả định bảo thủ đã lưu.
Một SL net -1,00305625 USDT cho thấy ngân sách dự kiến không bảo đảm lỗ <=1 USDT.
Drawdown là đã chốt, chưa phải drawdown executable quote/mark-to-market.

234 setup khác 227 setup được truyền lại; không ép số trùng. Proxy thiếu book,
taker, sentiment/OI lịch sử và dùng funding đã biết tại signal cùng next-bar open.
Không kết luận bản mới tốt hơn hay kém hơn bản tốt nhất từ phép so không đồng nhất
này. +0,93% / +0,51% cũ vẫn là tham chiếu khác, không ghép làm bằng chứng mới.

## Ma trận / quyết định

| Vòng | Thay đổi | Dữ liệu | Kết quả / quyết định |
|---|---|---|---|
| B0 | Chẩn đoán ledger cũ | 10 mô phỏng đã dùng | 6/10 dương, +0,93295; giữ làm tham chiếu |
| R2 | Bridge / transport / log / resume | Unit + public smoke mới | Giữ công cụ đo; không thay chiến lược |
| H0 | Tái dựng baseline cố định | Cửa sổ tham chiếu lịch sử đã dùng | 234 setup, 10 đóng, +0,92272; không đạt mục tiêu; không dùng làm holdout |
| F1 | Duy nhất net RR TP1 >=1.0 sau chi phí | Chưa có tape bid/ask + exit/funding cùng entry trên cửa sổ độc lập | **Không adopt, mặc định OFF**; không thử ngưỡng khác |

Runner từng vướng serialize counter NumPy khi xuất báo cáo sau checkpoint.
Chỉ sửa kiểu counter JSON, không sửa signal, sizing, PnL hoặc dữ liệu. Audit
`output_format_fix_audit.json` giữ hash source trước/sau, fingerprint và hash
checkpoint kinh tế giống hệt; nguồn/manifest/chiến lược còn lại không đổi.
Baseline tiếp tục cùng cursor; không coi resume là cửa sổ hay mẫu độc lập.

## Lệnh đã chạy

```bash
.venv/bin/python -m unittest discover -s futures_demo/tests -v
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m compileall -q futures_demo scanner_core.py data_collector.py
.venv/bin/python -m futures_demo.scanner_recorder --record --symbols BTCUSDT ETHUSDT --output research_runs/round2-final-recorder --timeout-seconds 150
.venv/bin/python -m futures_demo.scanner_recorder --record --resume --symbols BTCUSDT ETHUSDT --output research_runs/round2-final-recorder --timeout-seconds 150
.venv/bin/python -m futures_demo.history_baseline --data research_data/baseline --output research_runs/baseline-v2 --budget-seconds 900
.venv/bin/python -m futures_demo.history_baseline --data research_data/baseline --output research_runs/baseline-v2 --budget-seconds 600 --resume
.venv/bin/python -m futures_demo.history_baseline --data research_data/baseline --output research_runs/baseline-v2 --budget-seconds 1 --resume
```

Source manifest/hash, runtime và QA trong `round2/`; toàn bộ 60.848 nến được
roundtrip Decimal lossless, không chỉ kiểm tra một mẫu. Corpus packed và SQLite
chỉ giữ trên máy đám mây: `/workspace/scratch/620d09b4a5bc/research_data/baseline`
và `research_runs/`. Downloader public tái tạo được cửa sổ; metadata transport
có thể khác nên kiểm tra numeric hashes, không trộn như mẫu độc lập.

## Blocker / bước tiếp theo

1. Thu tape quote sau retest tới lúc thoát trên **cửa sổ mới**; resume an toàn đã
   có, nhưng không tự chạy định kỳ hoặc dịch vụ. Hiện có 0 lệnh độc lập mới.
2. Exit/funding phải thuộc đúng entry/venue quan sát. Chưa có đủ tape để nối
   native paper exit với entry Demo khác giá; không hồi tố lợi nhuận từ chúng.
3. Chưa có phương thức cấp Demo credentials an toàn hoặc kiểm chứng account fill,
   SL/TP phía sàn, duplicate/restart/mất phản hồi. Signed/matching vẫn bị khóa;
   không cần và không yêu cầu gửi khóa qua chat ở giai đoạn công khai này.
4. Chỉ so filter với baseline trên cùng cửa sổ độc lập đủ quote/settlement/path,
   giữ mẫu số unfilled, báo net/setup, fill rate, drawdown và bất định. 10 đóng
   lịch sử là chẩn đoán dưới mốc sơ bộ 30–50, không chứng minh lợi nhuận.

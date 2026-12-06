# Vòng 5 — quote-paper lifecycle, phí/slip và funding

Hoàn thiện engine **offline, opt-in, research-only** qua
`python -m futures_demo.execution_study paper-replay`. Baseline/scanner, xác nhận
midpoint, ET/SL/TP, time-stop và learning gate không thay đổi. Không có lệnh ký,
credential, vốn thật, candidate activation hoặc service/schedule mới.

## Thay đổi cụ thể

| Phần | Hành vi / guard |
|---|---|
| Entry | Xác nhận retest từ nến đóng gốc; quote executable đầu tiên quan sát được sau xác nhận, long ask / short bid; fee/slip/tick/lot gốc |
| Sizing | 100 USDT tham chiếu, planned risk `min(1, 1% equity)` và notional <=100; hạ qty theo lot, minimum buộc vượt budget thì bỏ; một entry, cancel remainder, không DCA |
| Partial | Mức 0,8R, 50% original qty hạ theo lot; ghi từng slice thực sự fill, không tạo slice qty=0 |
| BE / SL | BE ở 1R, có hiệu lực từ nến kế tiếp; SL tại actual entry sau BE, chưa đạt trigger thì SL gốc; exit long bid / short ask |
| Terminal TP | `take_profit_1` gốc; phân biệt `PARTIAL_TP` với `TP_TERMINAL`, không tự biến TP2 tham chiếu thành exit |
| Time-stop | Giữ 12 nến/MFE <0,3R; chỉ hành động khi timestamp quote sàn hoặc candle đóng chứng minh mốc đóng nến đã qua; dùng quote sau đó để khớp, không dùng OHLC làm giá exit |
| Liquidity | Tổng slice trên cùng quote không vượt size đúng phía; terminal intent đã trigger tiếp tục ở quote sau, không chờ giá tốt hơn |
| Gap / thứ tự | Không sort input; stale/future/duplicate/out-of-order/gap giữ trạng thái chưa hoàn chỉnh và sole portfolio slot; không có closed/PnL/label giả qua gap |
| Funding | History public Demo riêng, pagination/range/server clock/provenance, qty còn mở và markPrice tại settlement; signed long/short, không thay mark bằng entry |
| Data / capital | Thiếu proof/mark hoặc boundary không xác định => net null; sau close, không size entry khác từ funding credit/charge chưa biết; chỉ unlock khi evidence đã có theo receipt time |

Dispatch latency paper giả định 0 tại **thời điểm nhận quote**, không fill ở
book-event timestamp cũ. Cả book timestamp và receive time được giữ; funding
nằm trong khoảng bất định này không được gán thứ tự tùy ý. Phí 6 bps/fill và
slip 2 bps mỗi chiều là giả định gốc, chưa phải tier/impact/latency account Demo.
Một market price jump trong chuỗi quote liên tục có thể fill SL tệ hơn mức SL;
trần 1% là planned risk, không phải bảo đảm realized loss.

## Funding: bằng chứng và ranh giới

Nguồn: [API funding history](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Get-Funding-Rate-History)
và [FAQ Binance về funding](https://www.binance.com/en/support/faq/detail/360033525031).
Chi phí paper là `direction * remaining_qty * settlement_mark * settled_rate`;
rate dương khiến long trả, short nhận, rate âm đảo dấu. Không giả định chu kỳ
8 giờ cố định hoặc dùng predicted rate để thay settlement history.

FAQ ghi nhận transaction time có thể lệch khoảng 15 giây. Vì public history
không cung cấp account fill/charge ordering, guard bảo thủ loại nhãn khi bất kỳ
entry/partial/exit nằm trong ±15 giây quanh fundingTime, cộng book→receive
uncertainty. Query proof phải phủ padding hai đầu và response phải exhausted;
thiếu range, missing mark, pagination thiếu hoặc overlap mâu thuẫn không thành
funding 0. Nhãn chỉ available sau receipt của evidence cần thiết.

PnL terminal có thể reconcile nếu inventory không đổi trong vùng bất định.
Nếu có funding cost nhưng transaction time thật chưa đối soát, output chỉ có
DD theo **fundingTime danh nghĩa**; DD xác định là null và evaluation chưa đạt.
Outcome DD được tính riêng từ quote valuations/cash charges, không reorder
stream quyết định hoặc dùng funding quan sát sau để size entry trước đó.
Fixture phép toán có marker nominal riêng; override đó bị chặn với tape realtime.

## Kết quả thật qua CLI

Đã chạy đầy đủ:

```bash
.venv/bin/python -m futures_demo.execution_study capture-funding --start-ms 1796476843267 --end-ms 1796484043335 --output research_runs/forward-realtime-20261205-round4/round5_public_funding_padded.json
.venv/bin/python -m futures_demo.execution_study paper-replay --events research_runs/forward-realtime-20261205-round4/arrival.jsonl --funding research_runs/forward-realtime-20261205-round4/round5_public_funding_padded.json
.venv/bin/python -m futures_demo.execution_study paper-replay --events research_runs/forward-20261205-0809/arrival.jsonl
```

- GET Demo server-time + funding history BTC/ETH thành công. Hai response public
  exhausted trả **0 settlement** trong cửa sổ có padding 15 giây. Đây là bằng
  chứng nguồn/range cụ thể, không phải mặc định cost 0 cho dữ liệu thiếu.
- Tape 2 giờ giữ nguyên SHA-256
  `c9b890004066b4940343f81fcc955bece6fbd48d81145734ccc3a710c4b4a9db`:
  **7 setup, 0 entry proxy, 0 closed price path, 0 qualifying closed**;
  1 no-confirmation expired, 6 bị sole portfolio slot chặn. Net PnL/setup và DD
  **null**; evaluation false. Không có ET/SL/TP hoặc PnL thực để đánh giá.
- Tape 27 phút trước đó giữ nguyên SHA-256
  `fca019156761458008ece899e7d75b05311fb084d3a034f3df1a32333f618682`:
  **0 setup/entry/closed**, PnL null. Không gộp hai tape thành chuỗi liền mạch.
- Native candle-paper `OPEN` ở vòng trước vẫn chỉ là audit không allocation;
  không dùng entry đó để giả lập Demo fill của một setup baseline bị chặn.
- Không import output vào train store, không train, promote hay bật RR filter.
  Historical OHLCV proxy giữ riêng; fixtures chỉ kiểm tra cơ chế, không phải
  nhãn realtime. Mục tiêu 9/10 và mốc 30–50 closed chưa thể đánh giá.

Bằng chứng gọn:
[public funding responses](round5/public_demo_funding.json),
[CLI receipts/hash/test status](round5/paper_replay_receipt.json).
Raw tapes, DB, full CLI JSON và log giữ trên cloud; không upload log lặp lại.
Replay xác minh finalized cursor/contract/receipt và checksum trước khi đọc tape
recorder thật. Legacy `replay` còn giữ cho audit exit khai báo; dùng
`paper-replay` để chạy engine mới.

## Test và giới hạn đã biết

```bash
.venv/bin/python -m unittest discover -s futures_demo/tests -q
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m compileall -q futures_demo
```

**116 Demo/paper tests + 75 regression gốc đạt**. Bao gồm long/short, cả dấu
funding, partial còn inventory, TP/SL order, BE không có hiệu lực sớm, liquidity
partial/terminal, lot/slip/fee, time-stop không dùng OHLC để tặng fill, gap/tail,
late gap, book/receive uncertainty, funding exact/±15s boundary, missing mark,
range/pagination/overlap, capital lock và CLI. Credential headers, payload,
signature, POST, production host và redirect bị chặn trước network trong test.

TP/SL/partial/BE/funding có số tính được hiện **chỉ được kiểm chứng bằng fixture**.
Runtime thật chứng minh route công khai và replay tape không sinh lệnh giả;
chưa chứng minh nonempty settlement accounting hoặc lifecycle closed trên dữ
liệu realtime, queue/matching/impact hay fill account Demo. Không có latency
improvement claim. Linux/Python 3.12, NumPy 2.3.5; chưa xác nhận full pinned CI,
Python 3.10/3.13, Windows hay systemd. Không mở PR hoặc merge main để chạy CI.

Bước sau: thu cửa sổ forward mới đủ retest→entry→exit/coverage và funding proof
kịp thời, rồi đánh giá bằng cùng policy. Không cần Thái mở máy hay đưa khóa qua
chat cho phần public/paper này; không sửa chiến lược để ép phát sinh lệnh đóng.

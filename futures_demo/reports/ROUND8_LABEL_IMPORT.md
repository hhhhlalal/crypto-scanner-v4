# Nhập nhãn quote-paper offline, opt-in

Tiếp tục từ `6793b25bc05c32450f70dff878fbe80b24351a8e`, nhánh
`demo/binance-futures-execution-study-20261205`. Thay đổi này không gọi Binance,
thu tape, sửa chiến lược hoặc chạy train. Legacy importer tiếp tục từ chối
cohort có public statistics; đường mới không bỏ guard đó.

## Cách dùng sau khi có phiên đủ chuẩn

Đây là ví dụ thao tác **chưa chạy với dữ liệu thật**:

```bash
.venv/bin/python learning_cli.py demo-import-labels --import-labels \
  --session research_runs/NEW_FINAL_FORWARD_SESSION \
  --funding research_runs/NEW_FINAL_FORWARD_SESSION/funding-padded.json \
  --cohort-dir research_runs/NEW_PUBLIC_STATS_COHORT \
  --cohort-id public-stats-forward-v2
.venv/bin/python learning_cli.py demo-realtime-check \
  --state-dir research_runs/NEW_PUBLIC_STATS_COHORT
```

Không có `--import-labels` thì CLI tắt, không mở DB. Không có train flag trong
lệnh import. Dùng DB mới, riêng với store cũ và tape nguồn. Không tự chạy readiness
hay train sau import. Các quota 500 terminal/30 ngày/100 nhãn mới/24 giờ, purge,
frozen holdout và candidate-only hiện hành giữ nguyên.

`--mechanism-fixture` chỉ dùng kiểm thử: partition/source/DB profile phải là
fixture; mọi row `eligible=False`, và gate cohort chặn train kể cả một kết quả
readiness giả lập ready. Không dùng cờ này để làm đủ quota realtime.

## Bằng chứng và accounting

- Chỉ nhận một segment forward **final**, không resumed; kiểm tra hash/byte count
  giữa tape, receipt và checkpoint, manifest/registration, source profile v2,
  stream Demo BTC/ETH, strategy/policy/risk contract, cursor và số event/cycle.
  Giữ timestamp thứ tự ghi nhận, không sắp lại tape để tạo fill.
- Snapshot đặc trưng phải có schema, actual feature availability trước quyết định,
  đủ 6 cặp source thống kê, timestamp nguồn và first-observed cho từng row hash.
  Chặn future/late source, bucket taker chưa đóng, sai origin, tuổi/window OI,
  feature thiếu hoặc sai profile. Input không hợp lệ làm import bị từ chối trước
  khi tạo DB; không lặng lẽ bỏ setup khỏi mẫu số.
- Chạy lại chính `paper_lifecycle`, không nhận nhãn/PnL do caller tự điền.
  ET long ask/short bid, TP1 partial, BE, TP terminal, SL, time-stop và sizing
  giữ nguyên. Lưu ET proxy, qty, planned risk, exits, partial/BE, phí, gross,
  funding và provenance. Chi phí 6 bps/fill + 2 bps slippage, 100 USDT tham chiếu,
  1% planned risk, một vị thế/entry, no DCA. Mỗi segment replay độc lập từ
  100 USDT; đây không phải equity liên tục/compounded giữa các segment.
- Chỉ gán net label khi có chuỗi quote đủ từ setup qua xác nhận đến thoát,
  không gap/sai geometry/stale/update order, và funding Demo public đủ coverage,
  pagination, dấu long/short, remaining quantity và padding 15 giây. PnL thiếu
  hoặc inventory/funding boundary mơ hồ giữ `None`, không điền 0.
- Giữ setup pending, unmeasured và không fill trong DB/mẫu số. Setup không fill
  chỉ nhận net 0 sau expiry đã quan sát, quote path/candle confirmation đầy đủ,
  allocator không bị gap chưa giải quyết và funding evidence đủ range; lưu rõ
  `position_never_opened`, không gọi đó là một lệnh thắng hay khớp sàn.
- `source_label_available_at_ms` giữ lúc đủ outcome/funding evidence.
  `label_available_at_ms` ít nhất là **lần import thực sự tạo nhãn**; reimport
  không làm mới timestamp đó. Readiness, fingerprint và chronological purge
  dùng availability này, không thay bằng thời điểm thoát paper. Vì vậy việc
  import muộn có thể làm một split không đủ mẫu sau purge; không hạ gate.

## Atomic, idempotent và tách cohort

Một transaction SQLite chứa cả manifest import, revision và mọi row. Dùng cùng
lease với readiness/candidate job. Import lại cùng fingerprint không thêm mẫu;
xung đột snapshot, terminal outcome, tape/funding/manifest hoặc dataset id bị
rollback cả transaction. Không nhận DB cũ/unbound, symlink hay DB production.

DB mới có thể nhận các segment mới **cùng profile**, không overlap và theo thời
gian; mỗi segment replay riêng, không nối qua gap. Dedupe setup id xuyên segment;
không trộn với store cũ/nguồn cũ. Legacy `--session` bị chặn đối với DB đã bind
cohort mới. Replay/importer code hash và feature/fee/policy profile bị khóa; đổi
mã semantics cần cohort/migration rõ ràng, không sửa nhãn âm thầm.

Nếu lần đầu chưa kèm funding, các row chưa có nhãn vẫn được lưu. Chỉ cho phép
bổ sung từ **không evidence → evidence** trên đúng tape bất biến khi snapshot
không đổi và chưa có terminal label; cập nhật atomic, lưu revision, không tăng
mẫu và dùng thời điểm nhãn mới thật sự khả dụng. Không âm thầm thay một funding
file đã dùng hoặc sửa terminal label đã chốt.

Các hash là kiểm tra tính nhất quán của artifact cục bộ, không phải chứng thực
mật mã rằng nội dung do sàn phát hành. Fill luôn mang nhãn **Demo quote paper
proxy**, `exchange_fill_verified=False`; mục tiêu label là net PnL mô phỏng.

## Đã kiểm thử / chưa xác minh

```bash
.venv/bin/python -m unittest discover -s futures_demo/tests -q
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m pytest tests/test_economic_learning.py -q
.venv/bin/python -m compileall -q futures_demo learning_cli.py
.venv/bin/python learning_cli.py demo-import-labels
```

**163 Demo tests + 75 regression policy gốc + 7 economic-learning đạt.** Bao gồm
CLI subprocess thật với fixture/DB tạm, default-off, idempotent, fixture không
thể giả dạng forward, nonzero funding long/short trước/sau partial, SL/TP/
time-stop/partial→BE, unfilled expiry, pending/unmeasured, missing funding,
quote/candle gap, bad book, final/hash/source/first-observed/late input,
rollback sau insert đầu, xung đột terminal, shared lock và label-availability purge.
Có thêm test contract forward 15m bằng artifact giả lập mang metadata forward
trong DB tạm, rồi xóa; đây chỉ kiểm tra nhánh validator, không chứng minh nguồn
sàn hay tạo mẫu realtime. Một warning plugin pytest cũ; không lỗi test.

Verification runtime CLI bằng fixture: import 1 row, valid terminal nghiên cứu
1, **eligible realtime 0**; lần hai thêm 0. Readiness fixture bị chặn. DB tạm đã
xóa; summary chỉ ở workspace
`research_runs/offline-label-import-20261207/verification.json`, không push raw
fixtures, DB hoặc log lặp. Payload store thật 7 row giữ SHA-256
`b88a28149d1497c23b88d5312ee786d239c253087f3be916124e6055a923db7c`
(chỉ đọc kiểm tra, không ingest/readiness write).

**Chưa nhập tape thật, chưa tạo nhãn realtime mới, chưa train/promote.** Chưa xác
minh importer trên một cohort public-stats forward thật đã đóng và có funding
proof; chưa có thêm bằng chứng ET/TP/SL/PnL thực tế hoặc khớp sàn. Không thử lại
kết nối Binance trong lượt này. Không thay lịch/service, tiền thật hoặc credentials.
Chưa chạy full pinned/multiplatform CI, Windows hoặc systemd. Kết quả test cơ chế
không chứng minh lợi nhuận hoặc đạt mục tiêu 9/10.

# Vòng 4 — realtime-only candidate gate và phiên Demo 2 giờ

Đây là quan sát công khai và nghiên cứu mô phỏng; không có lệnh sàn. Giữ
`volume-first-retest-v2` / `confirmed-partial-v1`, cả long/short, single-entry,
không DCA, vốn tham chiếu 100 USDT, planned risk `min(1 USDT, 1% equity)`,
notional tối đa 100 USDT và một setup active trong ledger so sánh. Không thay
xác nhận midpoint, SL/TP, partial/BE hoặc time-stop. RR 1.0 vẫn tắt mặc định.

## Ma trận thay đổi và trạng thái

| Hạng mục | Thay đổi | Bằng chứng / quyết định |
|---|---|---|
| Capture | Mở giới hạn foreground từ 30 lên 120 phút; lease chống overlap, cap 150.000 quote/segment và 48 MiB/tape | Runtime đủ 2 giờ, exit 0; CLI thứ hai bị chặn trước tạo output/runtime/network |
| Snapshot | Đóng băng `score.ml_features`, schema, cutoff và thời điểm quyết định thật | Snapshot realtime giữ native missing; không backfill feature từ tương lai |
| Ledger | `LearningStore` riêng lưu setup pending, unfilled/expired và đủ/không đủ chất lượng | 7 setup; 2 expired thiếu quote path, 5 chưa đủ terminal; 0 nhãn đủ gate |
| Candidate | `learning_cli demo-realtime-check`, minimum/new-label/time gate, fingerprint, cooldown, purge/fresh test window | 0 attempt, 0 model thật; không dùng `--force`, không train lặp |
| Promotion | Candidate-only; matched-outcome screen chưa thay replay danh mục | `accepted_for_paper=false`, `promoted=false`; cần complete quote-exit/funding và MTM replay |
| Trading strategy | Không thử biến thể giao dịch hoặc chọn ngưỡng trong cửa sổ này | Không có đối chứng PnL, không đánh giá được mục tiêu 9/10 |

Mã công cụ được push sau test ở `1329047`; kiểm tra read-only phát hiện probe
tempdir lúc import và đã sửa/test tại `f7e9f41`. Nguồn capture đã khởi chạy trước
các thay đổi reporting/lease sau đó được lưu và đối soát bằng SHA-256 trên cloud.
Không đổi logic feed, tín hiệu hoặc policy trong lúc thu. `base_commit` trong
registration là nền recorder `cebaec8`, không phải tuyên bố toàn bộ mã runtime
bằng commit đó; source hash cụ thể nằm trong receipt đính kèm.

## Cửa sổ mới đã chốt

- UTC: **2026-12-05 13:20:43.267 → 15:20:43.335**; span nhận dữ liệu
  7.200,068 giây, monotonic elapsed có cleanup 7.200,489 giây.
- 120 scan cycles; **85.370 quote**: BTC 56.082, ETH 29.288; **7 setup**.
- 0 Demo entry proxy, 0 qualifying closed, 0 exchange fills; không tính net
  PnL/setup vì lifecycle/coverage chưa đủ. Không chạy cặp RR 1.0/baseline.
- 346 khoảng `no_observed_book_update` theo ngưỡng 2 giây; **0 stream failure**,
  0 bad/stale/future/out-of-order quote được ghi nhận. Khoảng im lặng không
  mặc định đồng nghĩa mất kết nối, nhưng không cho phép lệnh đi xuyên gap.
- Coverage bảo thủ theo quy tắc gap đã đăng ký: **BTC 99,0893%, ETH 86,8274%**.
  Đây là tỷ lệ quan sát của segment; không chứng minh mọi lifecycle đều đủ.
- Exchange-event → local-receive age: median 61 ms, p95 84 ms, max 660 ms.
  Không phải độ trễ khớp lệnh hoặc one-way latency đã hiệu chuẩn.
- Native candle-paper audit có 1 `OPEN`, 1 `NO_CONFIRMATION_EXPIRED` ở trạng
  thái cuối. Native portfolio allocation tắt. `OPEN` đó không phải Demo quote
  fill, không được cộng thành giao dịch vốn 100 USDT hoặc nhãn train.

Tape 29.547.648 byte, SHA-256
`c9b890004066b4940343f81fcc955bece6fbd48d81145734ccc3a710c4b4a9db`.
Tape/receipt/summary/cursor hash và byte count đã khớp; cursor `final=true`,
lease đã nhả. Raw tape/DB/log giữ tại
`research_runs/forward-realtime-20261205-round4`; không upload lên GitHub.
Receipt gọn: [realtime_capture_receipt.json](round4/realtime_capture_receipt.json).

## Readiness và nguồn dữ liệu

| Nguồn | Setup | Terminal đủ chất lượng cho train realtime | Ghi chú |
|---|---:|---:|---|
| Forward Demo 08:10–08:37 UTC, vòng trước | 0 | 0 | 13.712 quote, giữ cửa sổ riêng |
| Forward Demo mới, 2 giờ | 7 | 0 | 1 no-confirmation expired + 1 busy expired thiếu quote path; 5 busy chưa hết hạn |
| Historical OHLCV proxy vòng 2 | 234 | **0 được dùng** | 10 closed proxy chỉ benchmark đã dùng; không đưa vào quota hoặc đánh giá realtime |
| Fixture giả lập | Không phải dữ liệu thị trường | **0 được dùng** | Chỉ test cơ chế trong thư mục tạm |

Có **0 nhãn realtime hợp lệ**, còn thiếu **500** so với minimum 500; đồng thời
cần ít nhất 100 nhãn mới và span 30 ngày. Raw quote không phải mẫu train.
LightGBM và XGBoost chưa có trong runtime; dependency gate chặn trước claim
attempt. Không tạo train/validation/test thật, không fit model thật và không
thay model scanner. [Readiness thực tế](round4/realtime_readiness.json) giữ số
mẫu, lý do chất lượng, nguồn và fingerprint. SQLite riêng xác nhận `model_runs=0`
và không có metadata attempt của job này.

Khi đủ dữ liệu thật, job đóng băng snapshot trước fit, chia 70/15/15 theo thời
gian, purge theo horizon và thời điểm nhãn thực sự đã có, mỗi phần >=20 mẫu.
Test window đã thử không được tái dùng; pending/ineligible trong cohort test
chặn việc chấm. Mẫu số giữ setup không fill. Matched-outcome screen không tự
chấp nhận model vì bỏ setup có thể giải phóng slot cho setup khác: cần replay
đúng hai danh mục trên cùng cửa sổ quote mới và kiểm tra MTM drawdown/risk.

## Lệnh chạy và kiểm chứng

```bash
.venv/bin/python -m futures_demo.forward_session --record --minutes 120 --output research_runs/forward-realtime-20261205-round4
.venv/bin/python -m unittest discover -s futures_demo/tests -q
.venv/bin/python -m pytest tests/test_feedback.py tests/test_execution_replay.py tests/test_single_entry_execution.py tests/test_p8_sizing_correctness.py -q
.venv/bin/python -m compileall -q futures_demo learning_cli.py
.venv/bin/python -m futures_demo.forward_session
.venv/bin/python learning_cli.py demo-realtime-check --state-dir research_runs/realtime-learning-round4 --session research_runs/forward-20261205-0809 --session research_runs/forward-realtime-20261205-round4 --train-candidate
```

**83 Demo/realtime tests + 75 regression gốc đạt**. Đã kiểm tra đủ/thiếu mẫu,
fingerprint trùng, cooldown, lỗi fit không tự retry, purge/leakage, cohort có
pending/unfilled, coverage union/tail, endpoint isolation và default-off.
Nhánh đủ mẫu/backend fit dùng mock tách biệt; không gọi đó là train thực.
Smoke thật gồm public Demo WebSocket đúng route, scanner entry point 120 chu
kỳ, CLI overlap bị chặn, default-off trong sandbox read-only và CLI readiness
trên hai tape thật đã final. Mọi POST/signed-test/order path của Demo wrapper
và production host đều bị chặn trong test trước network; scanner public-only
không có credentials. Production public market GET chỉ làm feature/warmup,
không chuyển quote Demo qua production.

Runtime kiểm chứng là Linux/Python 3.12, NumPy 2.3.5 (khác pin 2.2.6). Đây
không phải xác nhận full pinned CI, Python 3.10/3.13, Windows hoặc systemd.
Workflow hiện chỉ chạy ở main/PR; không mở PR, không merge main để ép CI chạy.
Không có POST Binance, lệnh ký, vốn thật, mua credit, dịch vụ/cron/lịch mới.

## Checkpoint và bước tiếp

Tiếp tục bằng lịch Dot hiện có; import các session final vào cùng state-dir để
giữ dedupe. Resume cùng tape/DB chỉ sau khi cursor/hash/contract đã xác minh;
gap giữa phiên được giữ. Tape hiện gần 30 MB, nên resume sẽ dừng nếu chạm cap
48 MiB; không tăng cap giữa cửa sổ để ép đủ dữ liệu hoặc tạo chuỗi giả liên tục.
Một checkpoint không final sau crash phải được đối soát trước khi resume.

Còn thiếu: thêm nhãn terminal forward đủ coverage, complete quote-exit/funding
adapter cho cùng entry và replay danh mục hai nhánh/MTM, runtime dependency
trước fit thật, và dữ liệu theo thời gian đủ gate. Độ bất định hiện rất lớn vì
0 qualifying closed. Mốc 30–50 closed và mục tiêu 9/10 chưa thể đánh giá. Không
cần Thái mở máy hoặc gửi khóa qua chat cho giai đoạn thu public này.

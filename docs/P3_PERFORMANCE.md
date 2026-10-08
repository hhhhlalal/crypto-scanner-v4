# Alpha.27 — P3: giảm chờ và đo độ trễ thực thi paper

Nền: main `8f5849a7ddb214aa66328b7c0d2b96b80a4933a5`, P2/PR #44 đã merge,
cả 5 job CI Windows/Linux/x64/ARM64 thành công.

## Đã làm

| Hạng mục | Hành vi Alpha.27 |
|---|---|
| AI shadow | Trả setup ngay sau scoring; review bản sao ở nền, tối đa một batch và 2 lời gọi AI đồng thời. Batch mới bị bỏ qua có trạng thái `skipped_busy` nếu worker còn bận. Không xếp hàng tín hiệu cũ. |
| Kết quả AI | Không sửa ngược score/giá/vốn đã trả về. Audit ghi `ai_scanner_shadow_v2` với thời điểm yêu cầu, đọc board và hoàn tất; trạng thái worker nằm trong `learning_summary.ai_shadow`. Veto vẫn chờ kết quả và lỗi thì chặn setup. |
| Matching | Một executor riêng có một thread, tuần tự; không phải chờ scanner/train/display xếp trong default thread pool. Queue vẫn giới hạn dung lượng và await khi đầy, không gộp tick làm mất SL/TP. |
| Shutdown | Hủy coroutine chờ matching không đồng nghĩa dừng thread SQLite. Chờ writer thực sự hoàn tất trước khi đóng tape; startup lỗi cũng đóng tài nguyên. Quá hạn drain vẫn đánh dấu tape chưa hoàn chỉnh. |
| Freshness | Live matcher tính lại thời gian sau khi lấy khóa ghi SQLite, ngăn quote đã hết TTL trong lúc chờ DB làm khớp lệnh. Replay có `now_ms` tường minh vẫn dùng đồng hồ mô phỏng. |
| Giảm ghi DB | Telemetry ghi tối đa một lần/5 giây và khi shutdown, thay cho mỗi vòng khoảng 1 giây. Fill/exit/ledger vẫn ghi theo từng quote; snapshot liquidity được chuyển khỏi event loop sang thread. |
| CPU | TA mặc định tối đa 4 worker, chừa một logical CPU khi có thể. Trainer ensemble dùng mặc định 1 thread cho LightGBM/XGBoost và khâu tạo DMatrix. |
| Quan sát | Thêm p50/p95/p99 thời gian mở connection/chờ khóa DB, thời gian producer chờ queue, high-water queue và capacity. Giữ các độ trễ nhận/queue/matching/event-to-commit trước đó. |
| Tái đo | Script offline tạo DB tạm và đo cùng thao tác trên hai checkout, có tùy chọn bật tape. Không dùng tài khoản hay lệnh sàn. |

`queued` trên score là trạng thái tại lúc scan trả về, không phải thông báo AI đã chấp thuận.
Audit nền có thể sử dụng board đọc sau thời điểm tạo setup; có timestamp riêng và chỉ dùng
để quan sát, không được dùng làm feature/nhãn point-in-time nếu chưa căn chỉnh thời gian.

## Cấu hình

```dotenv
AI_REVIEW_MODE=shadow
EXECUTION_QUEUE_CAPACITY=2048
EXECUTION_BATCH_SIZE=64
EXECUTION_METRICS_INTERVAL_SECONDS=5
ML_TRAINING_THREADS=1
# TA_WORKERS=1
```

- Queue: 1–65536; batch: 1–1024; chu kỳ metrics: 1–300 giây.
- TA: mặc định `max(1, min(4, logical_cpu_count - 1))`; TA/training override: 1–32.
- Giảm queue không làm matching nhanh hơn; khi đầy, producer phải chờ và dữ liệu có thể
  hết TTL. Tăng queue cũng không khắc phục throughput thiếu. Giữ TTL entry/exit của P2.
- Các histogram giữ 2048 mẫu gần nhất, không phải toàn bộ lịch sử. `queue_ms` bao gồm
  thời gian producer chờ capacity và thời gian dispatch. `db_wait_ms` gồm mở connection,
  PRAGMA và lấy khóa `BEGIN IMMEDIATE`, không phải toàn bộ thời gian SQL.
- `matching_ms`/`event_to_commit_ms` còn gồm bước sync portfolio và receipt tape sau commit;
  không diễn giải chúng là thời gian tính tín hiệu thuần túy.

## Benchmark local — 08/10/2026

Linux x86_64, Python 3.12.14, môi trường báo 9 logical CPU, SQLite tạm, một vị thế scalp.
500 quote/scenario cho steady state và 30 mẫu tranh chấp thread pool. Chạy từng scenario
tuần tự, không chạy pytest đồng thời. Đây là một lần đo minh họa, không phải kiểm định
statistical speedup hay cam kết latency production.

| Roundtrip dispatch → matcher hoàn tất (ms) | p50 | p95 | p99 |
|---|---:|---:|---:|
| P2, không chặn pool | 1.361 | 3.193 | 4.640 |
| P3, không chặn pool | 1.292 | 2.230 | 3.090 |
| P2, pool chung bị giữ 100 ms có chủ đích | 103.770 | 110.315 | 123.439 |
| P3, cùng kịch bản giữ pool chung | 1.420 | 2.085 | 2.115 |

Kết quả kiểm chứng việc tách hàng chờ executor trong **kịch bản nhân tạo**. Không suy ra
độ trễ mạng/sàn, tốc độ khi DB lớn, throughput tối đa, lợi nhuận hoặc hiệu năng trên
Windows/Oracle ARM từ số liệu này. Số đo có bật tape và metadata đầy đủ nằm trong
[alpha27-local.json](benchmarks/alpha27-local.json).

```bash
# Từ checkout Alpha.27; checkout P2 riêng tại ../p2
python benchmarks/execution_latency.py --repo ../p2 --dispatch shared
python benchmarks/execution_latency.py
python benchmarks/execution_latency.py --recording
```

Các tham số `--quotes`, `--contention-samples`, `--blocked-pool-ms` điều chỉnh workload.
Script giữ DB/tape trong thư mục tạm và xóa sau đo; in JSON ra stdout để lưu kết quả.

## Kiểm thử

- 23 regression P3: shadow tách dữ liệu, busy/concurrency/cancel/error, routing shadow/veto,
  pool chung bận, cancel writer, startup/batch failure, queue đầy giữ stop touch,
  TTL sau chờ DB, đồng hồ replay, throttle metrics, budget và tham số native training.
- Full suite local trước 3 regression cuối: 743 passed, 74 subtests passed; 1 lỗi môi trường
  `test_sigkill_releases_lock_but_never_leaves_healthy_state`: namespace không cung cấp
  `/proc/<child-pid>/stat`. File runtime/test này không thay đổi; cần CI Linux xác nhận.
- Sau bổ sung: cả 23 regression P3 thành công. 11 JavaScript tests thành công.
- CI của PR là nguồn xác nhận cho Windows/Linux và full suite trên bản commit cuối.

## Chưa làm / cần đo tiếp

| Việc | Điều kiện hoàn thành |
|---|---|
| Đo máy đích | Chạy script trên Windows và Oracle ARM, thêm telemetry khi paper chạy dữ liệu thật; ghi p95/p99, queue, db_wait, CPU/RAM và quy mô DB. |
| Tách process/DB | Executor riêng chưa loại bỏ GIL, tranh CPU hoặc khóa ghi SQLite giữa các worker. Chỉ cân nhắc process riêng/DB writer riêng sau profiling, cần thiết kế đồng bộ ledger/replay. |
| DB nặng và tape | DB còn một writer, busy timeout hiện tại vẫn có thể dài. Tape vẫn fsync đồng bộ trong matching; chưa batching transaction hoặc thay đổi durability. Chưa đo SSD/mạng máy đích. |
| Native CPU khác | Budget mới áp dụng TA và ensemble trainer; chưa kiểm soát tất cả BLAS/NumPy/sklearn hay mọi model inference. |
| Nguồn dữ liệu | Backpressure không chứng minh feed sàn đầy đủ. Mất kết nối/quá TTL vẫn có thể bỏ lỡ touch; engine không giả lập khớp bằng quote cũ. |
| P4 | Feature missingness/schema version, provenance/cache, PSI dữ liệu hằng, dataset theo symbol/exchange và archive trước cleanup. |
| P5–P7 | Chiến lược theo regime với holdout có chi phí; adaptive candidate/champion; dashboard/PWA trước khi cân nhắc Windows/APK. |

Không tự bật cleanup, không xóa dữ liệu người dùng. Paper-only, single-entry, không DCA;
giới hạn rủi ro và các gate P2 giữ nguyên. Hoàn thành phiên bản này thì báo đã làm/chưa làm
và hỏi người dùng trước khi bắt đầu P4.

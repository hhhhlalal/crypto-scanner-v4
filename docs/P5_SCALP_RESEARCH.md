# P5 / Alpha.29 — Scalping theo regime

P4 đã merge vào main `081c525`, cả 5 job CI thành công. P5 bổ sung bộ lọc nghiên cứu
trên setup `scalp-single-entry-v1`, không bật chiến lược mới vào vốn paper/live.

## Đã triển khai

- Ba giả thuyết cố định, đối xứng LONG/SHORT: breakout–retest theo trend với volume,
  sweep–reclaim trong range, và xác nhận taker flow theo trend. Dùng tối đa 32 nến đóng,
  kiểm tra continuity, timestamp và hình học OHLCV. Ngưỡng không tối ưu lại theo holdout.
- Snapshot quyết định/regime lưu lúc đăng ký scalp. Fine 5m đã fetch được tái sử dụng;
  không chạy research/bootstrap trên đường quote → matching.
- `SCALP_RESEARCH_TAKER_FLOW=true` bật một batch lấy aggregate taker flow ở nền,
  giới hạn bằng shortlist hiện có. Mặc định tắt. Chỉ dữ liệu quan sát trước signal mới
  được dùng ở chu kỳ sau; TTL một nến 5m. Không thay volume nến cho taker flow thật.
- Research dùng net R thực của các lệnh paper single-entry đã đóng, gồm chi phí engine
  đã ghi; no-fill có utility 0. Stress trừ thêm 6 bps roundtrip theo risk tại entry.
  Đây là replay **lọc setup**, không phải mô phỏng đường giá/khớp lệnh mới.
- Mọi setup đã đủ horizon đều ở mẫu số; missing history/flow/outcome làm giảm coverage.
  Không trộn dữ liệu DCA hoặc execution model cũ. Chặn duplicate contract và vượt budget.
- Ba đoạn walk-forward cố định ở research, purge horizon giữa các đoạn; chọn một winner
  trên research, khóa trước khi mở holdout. Bootstrap theo block lịch 7 ngày gom tất cả
  coin; Bonferroni cho ba giả thuyết research. Ngưỡng mặc định: 200 research, 100 holdout,
  30 fills của bộ lọc, 28 ngày, 4 block, coverage ≥95%, utility và stress đều dương.
- Forward enrollment bắt đầu sau research, cửa sổ cố định 30 ngày. Capture quyết định
  trong transaction tạo setup trước fill, không cho sửa/xóa capture; missing capture chặn
  nghiệm thu. Chỉ một candidate đã qua holdout được quan sát; không tự áp dụng.
- Snapshot config, dataset fingerprint, engine fingerprint và kết quả khóa trong SQLite.
  `--new-window` chỉ dùng dữ liệu sau cửa sổ trước; không mở lại holdout cũ.

```powershell
python learning_cli.py scalp-research
python learning_cli.py scalp-research-status
python learning_cli.py scalp-forward-start
python learning_cli.py scalp-forward-report
# Chỉ sau khi thí nghiệm trước hoàn tất và có dữ liệu mới độc lập:
python learning_cli.py scalp-research --new-window
```

Chạy từ checkout và cấu hình database hiện hành; các lệnh ghi kết quả research, không
sửa lệnh sàn hoặc risk limits. Khi thiếu mẫu, kết quả là `insufficient_data` và giữ baseline.
Thay engine trong forward đang chạy sẽ bị chặn, không nới fingerprint để vượt gate.

## Giới hạn / chưa có bằng chứng thực nghiệm

Chưa chạy trên database người dùng, chưa chứng minh chiến lược có lợi nhuận. Mẫu chỉ gồm
setup engine hiện tại đã phát hiện: không chứng minh khả năng bắt cơ hội chưa từng được
phát hiện, không mô phỏng portfolio phản thực khi một setup bị lọc mở chỗ cho setup khác.
Sweep trong range có thể ít mẫu vì baseline scalp vốn lọc theo tide; đây là thiếu coverage
cần đo, không được gọi là chiến lược thất bại/thành công khi chưa đủ dữ liệu.

Flow mặc định chưa thu nên hypothesis đó báo missing; historical fallback chỉ dựng lại
nến đã đóng, không tái tạo order book/taker tape. Benchmark tick đầy đủ tiếp tục dùng
`learning/scalp_replay.py` với tape đến theo thứ tự thực. Walk-forward P5 kiểm tra độ bền
qua ba đoạn thời gian của các quy tắc cố định, không phải optimizer rolling training.

Kiểm thử P5 và matching/performance liên quan: 53 tests passed. CI kiểm tra toàn suite.
Không tăng risk, không DCA, không bỏ các gate P1–P4. Tiếp theo P6 và P7 theo quyền đã cấp.

# Changelog v4.0.0-alpha.2 — Lifecycle rõ ràng + Daily Learning Jobs

## Sửa nhầm trạng thái entry

- Giá live nằm trong vùng không còn hiển thị chung chung là `TRONG VÙNG`.
- `LIVE CHẠM · CHỜ NẾN ĐÓNG`: quan sát intrabar, chưa có fill.
- `ĐÃ CHẠM · CHỜ XÁC NHẬN`: nến đóng đã chạm, vẫn chưa có fill.
- `GIÁ CŨ TRONG VÙNG`: mark stale, không được dùng kết luận entry.
- Chỉ `OPEN/PARTIAL_OPEN` xuất hiện ở bảng lệnh đã khớp và được tính PnL.
- Dashboard hiển thị flow entry ngay phía trên vị thế để tránh hiểu nhầm.

Không thay đổi quy tắc causal: lifecycle, TP/SL và training vẫn chỉ dùng nến
đã đóng. Giá live chỉ phục vụ quan sát.

## Daily learning/backtest ledger

- Thêm bảng SQLite `training_jobs` và index recent-job.
- `main.py` claim đúng một slot UTC mỗi ngày; transaction SQLite chống train
  trùng khi restart hoặc có nhiều process.
- Job RUNNING bỏ dở có lease timeout để lần chạy sau nhận lại an toàn.
- Mỗi job chạy train candidate có gate, meta candidate-only, active-model OOS
  backtest, retest-plan backtest và outcome analysis.
- Candidate chỉ promote qua logic gate hiện hữu; chế độ live vẫn chặn promote.
- Training App hiển thị lịch kế tiếp, job gần nhất và 10 job audit gần đây.
- Thêm API read-only `GET /api/v1/training/jobs` và CLI
  `python learning_cli.py training-jobs --limit 20`.

## Cấu hình

```env
LEARNING_DAILY_MAINTENANCE=true
LEARNING_DAILY_HOUR_UTC=0
LEARNING_DAILY_MINUTE_UTC=15
LEARNING_MAINTENANCE_STALE_HOURS=2
```

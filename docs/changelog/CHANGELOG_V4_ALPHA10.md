# Changelog v4.0.0-alpha.10 — Regime-aware evaluation

## Mục tiêu

Đo độ bền của setup trong các trạng thái thị trường khác nhau mà không nhìn
tương lai, không gộp dữ liệu proxy với paper-forward và không tự thay đổi
policy từ các segment nhỏ.

## Đã triển khai

- Classifier point-in-time dùng `trend_score`, `adx_1h` và
  `bb_bandwidth_pctile_1h` đã lưu trong `feature_json`.
- Hai trục độc lập: market structure và volatility; thêm alignment theo
  LONG/SHORT cùng `combined_regime` cho phân tích giao nhau.
- Effective classifier version hash toàn bộ threshold để thay đổi cấu hình
  không diễn giải lại tag cũ dưới cùng một version.
- SQLite migration idempotent cho `signal_samples` và `paper_trades`; sample
  mới được tag ngay tại lúc ghi.
- Backfill tăng dần, xếp chung theo signal-time và có hard limit mỗi run;
  không tải future bars hoặc gọi API sàn.
- Báo cáo riêng `paper_forward` và `historical_proxy`; low-level evaluator từ
  chối frame có nhiều provenance.
- Metric theo market regime, trend, volatility, side alignment và tổ hợp:
  fill-rate, positive net-rate, net-R, utility-R/setup, profit factor,
  drawdown và time span.
- Gate mặc định 30 terminal outcome + 10 fill/segment. Segment nhỏ vẫn hiển
  thị dưới dạng `descriptive_only`, không được xếp best/worst.
- CLI `regime-evaluation` hỗ trợ đọc latest, chọn source, hard limit và tắt
  ghi backfill trong lượt chạy.
- Daily maintenance chạy fail-open và Training App hiển thị paper/proxy ở hai
  ô riêng.
- Báo cáo được lưu vào metadata theo `STRATEGY_VERSION`, JSON strict không
  chứa NaN/Infinity không hợp lệ.

## Ranh giới an toàn

- `advisory_only=true`, `auto_applied=false`.
- Không lọc/rerank setup, không đổi Entry/TP/SL, không cấp vốn paper.
- Không đặt lệnh và không gọi private exchange API.
- Không dùng outcome hoặc future bar để gắn regime.
- Historical OHLCV proxy chỉ tạo giả thuyết; không được nâng thành bằng chứng
  forward hoặc gộp với paper-forward.

## Lệnh kiểm tra

```powershell
python learning_cli.py --version
python learning_cli.py regime-evaluation
python learning_cli.py regime-evaluation --latest
python -m unittest tests.test_regime_evaluation -v
python -m unittest discover -s tests -v
```

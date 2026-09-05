# Adaptive Learning / Backtest Upgrade

## Data quality và point-in-time store

- Loại nến chưa đóng trước khi tính TA; phát hiện duplicate, giá trị OHLCV
  sai, missing interval và stale frame.
- SQLite WAL store cho bars, feature snapshots, labels, retest outcomes và
  model registry.
- Feature timestamp là thời điểm mọi dữ liệu đã thực sự sẵn sàng, không phải
  thời điểm scanner tình cờ chạy.

## Labels và backtest

- Triple-barrier labels theo ATR, có horizon cố định và sample weight thấp
  hơn cho label theo horizon close.
- Same-bar TP/SL được loại khỏi dataset directional và tính SL bảo thủ cho
  kế hoạch giao dịch.
- Mẫu có nến outcome đứt quãng bị loại (`INVALID_DATA_GAP`); TP cùng nến vừa
  fill không được tính thắng khi chưa biết intrabar path.
- Theo dõi entry fill, TP1, SL, expiry, MFE, MAE và R multiple.
- Cost model gồm fee hai phía, slippage hai phía và funding theo thời gian
  giữ lệnh thực tế; backtest dùng return tại barrier nếu đã thoát sớm.
- Event-driven backtester vào ở open nến kế tiếp, tránh look-ahead.

## Adaptive ML

- Feature ML volume-first, scale-neutral giữa các coin.
- Chronological split + purge gap + ba fold walk-forward.
- Platt calibration và lưu metadata cạnh model LightGBM.
- Candidate registry; active model chỉ được thay khi qua toàn bộ promotion
  gate về AUC, Brier, expectancy, số lệnh và drawdown.
- Backtest active model chỉ đọc vùng ngoài mẫu; dataset được cô lập theo
  `STRATEGY_VERSION` để tránh trộn schema cũ/mới.
- Auto-promotion bị khóa cứng trong `LEARNING_MODE=live`.

## CLI

- `collect`: backfill OHLCV; hỗ trợ `--top-liquid N --new-only` để tự chọn
  thêm perpetual USDT Futures thanh khoản cao và không tải lại coin đã đủ dữ liệu.
- `bootstrap`: tái tạo historical point-in-time features.
- `resolve`: gắn nhãn/outcome.
- `train`: train candidate và promotion gate.
- `backtest`: báo cáo active model + retest plans.
- `status`: kiểm kê bars/samples/model runs.

## Quality-of-life

- Tự sửa timeframe `1` thành `1d` nếu PowerShell diễn giải hậu tố Decimal.
- VWAP dùng bản UTC-naive nội bộ rồi gắn lại UTC, chấm dứt cảnh báo timezone
  lặp hàng nghìn lần khi bootstrap mà không thay đổi timestamp nguồn.

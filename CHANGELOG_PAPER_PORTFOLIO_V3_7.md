# Changelog v3.7 — Paper Portfolio 100 USDT

## Tài khoản và position sizing

- Thêm `learning/paper_portfolio.py`: ledger bền qua restart trong SQLite.
- Vốn ban đầu mặc định 100 USDT; balance chỉ đổi khi lệnh đã đóng.
- Entry chưa khớp không dùng vốn.
- Khi fill, risk tại SL tối đa 1% balance và margin tối đa 1% balance.
- Notional dùng max leverage của coin từ metadata sàn, có fallback 20x,
  override theo symbol và hard cap 125x.
- PnL USDT = actual-risk × net-R; net-R đã gồm fee, slippage và funding.
- Đồng bộ idempotent: restart/sync lặp không cộng PnL lần hai.

## Hiển thị

- Paper Board có khối vốn đầu, balance, equity, realized/unrealized PnL,
  drawdown, margin đang dùng và số lệnh thắng/thua.
- Mỗi LONG/SHORT mở hiển thị notional, margin, leverage, risk tại SL và PnL USDT.
- Thông báo fill/TP/SL được gắn sizing hoặc PnL tài khoản tương ứng.
- Thêm `paper_account.py`, `start_paper_account.bat`, CLI `paper-account` và
  `paper-account-history`.

## Tương thích

- DB hiện có được thêm `max_leverage_at_signal` và ba bảng portfolio bằng
  migration idempotent; không xóa bars, samples, model hay paper trades.
- Lệnh đóng trước lúc account được tạo không bị hồi tố mặc định. Lệnh đang mở
  được nhận vào ledger ở lần sync kế tiếp.

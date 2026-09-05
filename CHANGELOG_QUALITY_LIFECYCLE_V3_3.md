# Changelog v3.3

- Data Quality Gate v2: closed-candle, timezone/resolution-safe epoch, gap,
  alignment, duplicate conflict, stale, minimum-row và server clock cutoff.
- Retest lifecycle causal: confirmation, expiry, partial TP, break-even,
  time-stop, MFE/MAE và same-bar stop-first.
- Plan experiment registry: replay nhiều policy mà không ghi đè outcome cũ.
- Funding accounting dùng close-time bảo thủ của nến thoát.
- Outcome Analyzer theo net-R và phân nhóm.
- Meta-label trainer candidate-only, purge theo outcome thực, không tự nạp live.
- 50 automated tests bao phủ data quality, funding, lifecycle, replay,
  point-in-time meta features, LONG/SHORT, liquidity và notification order.


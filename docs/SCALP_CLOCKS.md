# Scalp signal clocks (scalp-clock-v1)

Each scalp trade now stores its times separately:

| column | meaning |
|---|---|
| `feature_available_at_ms` | close of the newest candle the features used (`ta.as_of_ms`), the trigger candle |
| `signal_decided_at_ms` | when the scanner registered the signal |
| `fill_eligible_at_ms` | earliest a quote may fill it: the decision time |
| `signal_age_ms`, `signal_clock_status` | decision minus feature time; `fresh` under 300 s, `stale` from 300 s, `future` if negative, `missing` without a feature clock |

Exchange and received times stay on the quotes.

The entry window still counts from the trigger candle (`signal_time_ms`). The
setup is about that candle, so a signal that reaches the scanner 12 minutes
late keeps 48 of its 60 minutes instead of getting a fresh hour. The age is now
stored and logged rather than hidden. Without a feature clock the decision time
stands in, as before, and the row is marked `missing`.

## Intent ids

`scalp_{exchange}_{symbol}_{trigger ms}_{side}_{hash of strategy and policy}`.
The same strategy, policy, symbol, side and trigger candle is one intent:
replaying it does not register a second trade. Another strategy or policy on
the same candle is a new intent. Trades registered before this version keep
their old ids; the per-symbol active limit still stops overlap with them.

## Decision log

`paper_signal_decisions` gets one row for every signal the scanner hands to
registration, with outcome `registered`, `duplicate`, `blocked_active` or
`invalid` and a reason (for example `same_intent`, `max_active_per_symbol`,
`ripple_not_confirmed`, `clock_stale`). The key is intent plus decision time,
so replaying the same call adds nothing. `signal_clock.coverage(conn)` reports
counts by trading mode, outcome, clock status and minute within the 15-minute
cycle.

## Not done yet

- Logging the swing (`register_setups`) and agent wave paths into the same
  table, so `SCALP_ONLY`, `HYBRID` and `SWING_ONLY` funnels can be compared at
  every entry point.
- Recording every opportunity before the scanner's top-5 cut.
- The scalp research forward capture still leaves out signals 300 s or older;
  they are now visible in the decision log as `stale`.

## Phễu quyết định theo chế độ và điểm vào (decision-funnel-v1)

`paper_signal_decisions` có thêm `strategy_type` (`SCALP`, `SWING`), `source`
(`scanner`, `agent_wave`), `signal_rank` và `ranked_count`. Bảng cũ được thêm
cột khi khởi động.

- **Swing**: mọi setup đưa vào `register_setups` có một dòng: `registered`,
  `duplicate`, `blocked_active` hoặc `invalid` với lý do.
- **Trước khi cắt top N**: `_run_scalp_pass` giữ các tín hiệu bị cắt ở
  `last_scalp_ranked_out` cùng thứ hạng. Chúng được ghi `ranked_out`, lý do
  `rank_<r>_of_<n>_cut_before_registration`, không tạo `paper_trades`.
- **HYBRID**: tín hiệu scalp được tính nhưng không được đăng ký vào
  `paper_trades` (chỉ `SCALP_ONLY` đăng ký). Chúng được ghi `not_registered`,
  lý do `scalp_not_registered_in_hybrid`, để phễu không coi đó là thiếu tín hiệu.
- **Agent-wave**: đăng ký với `source = agent_wave`; khi chỉ xem trước
  (không `execute`) thì ghi `not_registered` với lý do
  `agent_wave_preview_without_execute`.
- **Thu dữ liệu nghiên cứu**: `capture_plan` trả lý do khi không ghi một plan
  (ví dụ `research_skip_signal_age_300s`), và lý do đó nằm trong dòng
  `registered` của tín hiệu, thay vì bị bỏ âm thầm.

`coverage()` trả thêm `funnel`: số outcome theo chế độ, chiến lược và điểm vào.

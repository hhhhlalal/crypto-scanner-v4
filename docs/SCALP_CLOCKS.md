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

## Newest 1m and 5m candle used (scalp-clock-v2)

The feature clock above is the trigger candle of the main TA pass. The scalp
screens also read 1m and 5m candles fetched afterwards, so they can be newer.
Each scalp signal now carries `candle_close_ms`, the close of the last candle in
every frame it read (open time plus the timeframe), and registration stores:

| column | meaning |
|---|---|
| `fine_1m_close_ms`, `fine_5m_close_ms` | close of the newest 1m and 5m candle the screens used |
| `fine_age_ms`, `fine_clock_status` | decision minus the newer of the two; `fresh` under 300 s, `stale` from 300 s, `future` if a candle had not closed at the decision, `missing` without 1m or 5m data |

They are on `paper_trades` and on every scalp row of `paper_signal_decisions`,
including signals cut before registration. `coverage()` counts them per mode as
`fine_clock`.

The entry window and the intent id still count from the trigger candle. That
origin is kept on purpose: the setup is defined by the tide and trigger candle,
and moving it to the newest 1m close would give every late signal a fresh
window and change the ids of intents already registered. The fine clock is
recorded next to it so the two can be compared, not used to pass a check.

## Stale plans in the forward research capture (forward-capture-keeps-stale-v1)

The scalp research forward capture used to skip plans whose trigger candle was
300 s or more older than the decision (`research_skip_signal_age_300s`). Those
plans were still paper trades in the forward window, so the forward report
counted them as missing captures and the whole run ended `incomplete_capture`.
The historical cohort (`ScalpResearch._rows`) never filtered on age, so the two
cohorts also differed.

They are now kept: a stale plan is captured like a fresh one. The snapshot is
still anchored at the trigger candle, so it only uses candles closed before it,
and taker flow observed after it is rejected (`order_flow` reads
`missing_flow`, which lowers that filter's coverage rather than borrowing later
data). The forward report adds `clock_status_counts` (`fresh`, `stale`,
`missing`, `unknown` for rows from before the clock columns) and
`capture_policy`. When it compares, it also reports `comparison_fresh_only`,
the same comparison without stale plans; that is a diagnostic and never the
verdict.

Changing `learning/scalp_research.py` changes the research engine fingerprint,
so an experiment started before this version stops with `engine_changed`
instead of mixing the two capture rules. Rollback: revert the commit; captured
rows stay as they are (the table is append-only).

## Phễu quyết định theo chế độ và điểm vào (decision-funnel-v1)

`paper_signal_decisions` có thêm `strategy_type` (`SCALP`, `SWING`), `source`
(`scanner`, `agent_wave`), `signal_rank` và `ranked_count`. Bảng cũ được thêm
cột khi khởi động.

- **Swing**: mọi setup đưa vào `register_setups` có một dòng: `registered`,
  `duplicate`, `blocked_active` hoặc `invalid` với lý do.
- **Trước khi cắt top N**: `_run_scalp_pass` giữ các tín hiệu bị cắt ở
  `last_scalp_ranked_out` cùng thứ hạng. Chúng được ghi `ranked_out`, lý do
  `rank_<r>_of_<n>_cut_before_registration`, không tạo `paper_trades`.
- **HYBRID** (hybrid-scalp-registration-v1): tín hiệu scalp của scanner được
  đăng ký vào `paper_trades` như ở `SCALP_ONLY`, sau bước đăng ký setup swing
  của cùng chu kỳ, nên swing vẫn được ưu tiên với giới hạn vị thế mỗi coin
  (scalp trên coin đó ghi `blocked_active`, lý do `max_active_per_symbol`).
  Quay lui bằng `HYBRID_REGISTER_SCALP=false`: tín hiệu chỉ được ghi
  `not_registered`, lý do `scalp_not_registered_in_hybrid`, như trước.
- **Agent-wave**: đăng ký với `source = agent_wave`; khi chỉ xem trước
  (không `execute`) thì ghi `not_registered` với lý do
  `agent_wave_preview_without_execute`.
- **Thu dữ liệu nghiên cứu**: `capture_plan` trả lý do khi không ghi một plan
  (ví dụ `research_skip_outside_forward_window`), và lý do đó nằm trong dòng
  `registered` của tín hiệu, thay vì bị bỏ âm thầm.

`coverage()` trả thêm `funnel`: số outcome theo chế độ, chiến lược và điểm vào.

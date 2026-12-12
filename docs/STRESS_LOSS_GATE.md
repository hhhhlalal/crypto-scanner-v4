# Stress-loss gate (P1.3a · `stress-loss-gate-v2` từ R4b)

The paper account's existing limits stay as they are. The plan defaults are 100
USDT, 1% risk per trade, 4% total open risk, 3% same side, 2.2% margin per
trade, a 3% daily realized loss, 10% equity drawdown and 4 losses in a row.
These are operating limits: a gap through a stop can lose more than any of them.

Before a new entry is funded, two more tests run, both from the same equity
snapshot, so nothing already inside equity is counted twice.

| Test | What it checks | Blocks when |
|---|---|---|
| Close now | Equity after the exit fee and slippage on every open position at its mark, against the balance at the start of the UTC day | loss ≥ `max_daily_realized_loss_pct` (`CLOSE_NOW_DAILY_LOSS`) |
| All stops gapped | Each open position's remaining quantity closed at its adverse exit price (see R4b below), with exit costs there, plus the new trade's loss at its own gapped stop | drawdown from the peak ≥ `max_equity_drawdown_pct` (`ALL_STOPS_DRAWDOWN`) |

The existing daily breaker counts only closed trades, so open losses could take
the day past the limit before any of them closed. The close-now test covers
that. A part-closed position counts only its remaining quantity.

A refused entry is recorded as `BLOCKED_STRESS_LOSS` (event
`POSITION_BLOCKED_STRESS_LOSS`, with the gate's figures). Its outcome is still
tracked, and the opportunity accounting counts it as refused by account state.
Only new entries pass through the gate. Exits, stops and reductions never do.
Missing marks already block new entries earlier (`BLOCKED_MISSING_MARKS`); from R4b the gate also refuses on its own (`MARK_UNAVAILABLE`) if an open position has no reliable mark.

`stress_loss.risk_config_check(config)` lists the risk limits in force, how
they differ from the plan's defaults, and settings that cannot work: a
non-positive or non-finite limit, per-trade risk above the total cap, a
same-side cap above the total cap, a leverage override above the hard maximum.

## Settings

| Env | Default | Meaning |
|---|---|---|
| `PAPER_ACCOUNT_STRESS_LOSS_GATE` | `true` | Rollback: `false` restores the earlier behaviour |
| `PAPER_ACCOUNT_STRESS_STOP_GAP_BPS` | `50` | How far past the stop each stop is assumed to fill |

The gate is also off when `PAPER_ACCOUNT_CIRCUIT_BREAKERS_ENABLED=false`.

## R4b · Giá thoát bất lợi và stop đang hiệu lực (`stress-loss-gate-v2`)

Trước R4b, kịch bản "mọi stop gap" dời giá từ mark về stop ban đầu lùi thêm `gap_bps`. Khi mark đã xuyên
qua stop, phép dời này kéo giá về phía có lợi, nên cú sốc làm vốn tăng. Ví dụ tiêm vào: LONG 0,4 hợp đồng,
stop 99,8, mark 98, vốn 99,60. Giá thoát giả định là 99,301 và vốn sau sốc là 100,093, cao hơn cả đóng
ngay (99,572). SHORT đối xứng: mark 102, giá thoát 100,701, vốn 100,091.

Sau R4b:

- Giá thoát bất lợi: LONG lấy mức thấp hơn giữa mark và stop gap, SHORT lấy mức cao hơn. Cú sốc không bao giờ
  bán cao hơn mark (LONG) hay mua lại thấp hơn mark (SHORT).
- Hai stop cùng được tính và báo: stop đang hiệu lực tại thời điểm hỏi (`stop_in_force`; sau chốt một phần là
  `active_stop` hòa vốn, trước đó là stop ban đầu) và stop ban đầu, đặt tên riêng
  (`initial_stops_equity_usdt`). Cổng dùng kịch bản tệ hơn (`all_stops_basis =
  worse_of_stop_in_force_and_initial_stop`), nên không lỏng hơn trước R4b.
- Kết quả không vượt vốn đóng ngay (`close_now_equity_usdt`).
- Vị thế mở không có giá tin được thì chặn lệnh mới (`MARK_UNAVAILABLE`). Giá vào chỉ dùng để hiển thị.
- Báo cáo rủi ro (`risk_exposure.exposure`) lấy lỗ đuôi từ cùng hàm và báo thêm
  `tail_loss_stops_in_force_usdt`, `tail_loss_initial_stops_usdt`.

Chưa mô hình hóa: độ sâu sổ lệnh lúc thoát. Bộ khớp paper thoát ở giá bid/ask chạm và chỉ ghi nhãn khi khối
lượng ở mức chạm mỏng, nên stress cũng chỉ trừ phí và trượt giá cấu hình. Xem báo cáo R4b.

Kiểm thử ở `tests/test_r4b_stress_gap.py`, cả LONG và SHORT: mark đã xuyên stop, quét mark từ 97 tới 103
trước và sau chốt một phần, mark nằm giữa hòa vốn và stop ban đầu, stop hiệu lực trước và sau giờ chốt,
giá không tin được, và lỗ đuôi trong báo cáo rủi ro. Phát lại 96 tổ hợp giới hạn trên các kịch bản P1.3a:
không đổi quyết định nào so với main.

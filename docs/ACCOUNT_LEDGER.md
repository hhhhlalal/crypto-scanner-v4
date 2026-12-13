# Account ledger (account-ledger-v1)

`paper_account_ledger` is an append-only record of every money step of a paper
position. SQLite triggers refuse UPDATE and DELETE. A correction is a new
`ADJUSTMENT` row with `reverses_entry_id`, so the original stays readable.

| kind | when | amount |
|---|---|---|
| `RESERVE` | the portfolio funds a position | 0 (margin and risk in metadata) |
| `FILL` | the same moment | 0 (contracts and price) |
| `REJECT` | a gate or exchange rule refuses the position | 0 |
| `PRICE_PNL` | settlement | price PnL from the executed prices |
| `FEE` | settlement, one per fill | minus the exchange fee of that fill (fill-fees-v1) |
| `COSTS` | settlement | minus the rest of the tracker's cost-model estimate |
| `ADJUSTMENT` | balance floor, correction, or a balance from before the ledger | signed |
| `RELEASE`, `SETTLE` / `VOID` | settlement | 0 |

Each row has `occurred_at_ms` (when it happened) and `known_at_ms` (when the
system knew it). `balance(..., known_by_ms=t)` gives the balance as it stood at
a decision; without it, the balance as later settled.

Row ids come from account, trade, kind, leg and time. Replaying a step,
restarting, or feeding late data in another order cannot book money twice, and
a replay with a different amount raises `LedgerConflict`.

`PaperPortfolio.sync()` now returns `ledger`, the result of `reconcile`: the
ledger balance against the stored realized balance, within 0.000001 USDT. An
account that was settled before this version gets one opening `ADJUSTMENT`
the first time it starts.

## Open positions

An open position now carries its entry cost at once: notional times the entry
fee plus slippage (fee only when the fill walked the book, since that slippage
is already in the fill price). The exit fee and slippage are reported as
`open_exit_cost_reserve_usdt` and not booked, so nothing is charged twice when
the tracker's round-trip cost lands at settlement. Sizing reads this equity.

Funding cash per settlement for USD-M linear contracts is
`-side x base quantity held x mark x rate` (`funding_cash_flow`). The plan's
example, LONG 3 units at 100 and 0.01% then 2 units at 110 and 0.02%, is
-0.074 USDT.

## Funding from exchange settlements (funding-settlements-v1)

At settlement the funding part of the tracker's cost estimate is booked as its
own `FUNDING` row, leg `estimate` (`COSTS` then excludes it, so the total is
unchanged). The tracker now stores that part as `paper_trades.funding_cost_pct`.

Each `sync()` then looks for closed positions whose estimate is still standing.
When the stored exchange funding history (`funding_rates`, rate and mark price)
covers the whole hold, the estimate is reversed once by an `ADJUSTMENT` and each
settlement gets a `FUNDING` row, leg `settlement:<time>`, booked at the
settlement time:

    cash = -side x base quantity held x mark x rate

The base quantity is the filled contracts times the contract size, and after a
partial take-profit only the remainder. Coverage needs a settlement after the
exit (the history was read past it), a mark price on every settlement and no
gap between the fill, the settlements and that later one longer than 1.5
funding intervals. Otherwise the estimate stays. The stored balance moves by
the difference, and the portfolio event `FUNDING_RECONCILED` records it. Rows
are booked as known when the reconciliation ran, so `balance(known_by_ms=...)`
at an earlier decision does not change, and a re-run books nothing twice.

Reports: the snapshot has a `funding` block (positions and USDT settled from
exchange data versus still estimated). The economic replay drops the
`runtime_funding_is_context_estimate` block for a report only when every funded
position in it was settled from exchange data; the global check stays. In the
replay itself this rarely happens yet, because reconciliation runs on `sync()`
and a settlement published after the last fill or exit is not reached.

Rollback: `PAPER_ACCOUNT_FUNDING_FROM_SETTLEMENTS=false` books one `COSTS` row
and no reconciliation, as before.

## Margin after a partial take-profit (margin-release-v1)

When a partial take-profit closes part of a position, the margin of that part
is freed at the partial's time: the position then holds `margin x (1 - applied
fraction)`, with the applied fraction from the rounded partial (P0.5). `sync()`
books one `RELEASE` row with leg `partial` at that time, amount 0, with the
freed and held margin in its metadata. The final close's `RELEASE` then frees
only the rest, so the two add up to the margin reserved at the fill.

Reserved margin is read at the time asked about. A sizing decision before the
partial still sees the whole margin, so a later partial never changes an
earlier decision. The snapshot's `reserved_margin_usdt` and `free_balance_usdt`
and each open position's `held_margin_usdt` use the held margin.

Open risk at the stop is unchanged by this version.

Rollback: `PAPER_ACCOUNT_RELEASE_MARGIN_ON_PARTIAL=false` keeps the whole margin
until the final close, as before.

## Exchange fee per fill (fill-fees-v1)

At settlement each fill of the position books its exchange fee as its own `FEE`
row: leg `fill:entry`, `fill:partial` (when a partial take-profit filled) and
`fill:exit`. The fee is the fill's base quantity (contracts x contract size)
times its fill price times the fee rate per side (`BACKTEST_FEE_BPS_PER_SIDE`).
That rate is a taker rate, so every fill is booked as taker
(`liquidity = "taker_assumed"`). Each row keeps the fill's price, quantity,
notional and `fill_time_ms` in its metadata.

`COSTS` keeps the rest of the tracker's estimate: slippage not already in the
fill prices, and the gap between the model's fee (charged on the entry notional
on both sides) and the fees on the real fill notionals. Its metadata says
`excludes_fees` and gives `fees_usdt`. FEE + COSTS + FUNDING is still exactly the
position's cost, so the ledger agrees with the stored balance and nothing is
charged twice. A fill whose price or quantity is unknown books no `FEE` row,
and the whole estimate stays in `COSTS`.

Fees are booked at settlement time, like the other costs, so balance, daily
loss and peak read the same totals at the same moments as before. Booking the
entry fee at the fill itself needs the open-position equity model to stop
counting the incurred entry cost separately; it is not done here.

Rollback: `PAPER_LEDGER_FEE_PER_FILL=false` books one `COSTS` row as before.

## Phí phần chốt ghi ngay lúc chốt (R2b, fill-fees-v2, 13/12/2026)

Trước R2b, phí sàn của lần chốt một phần chỉ được ghi khi vị thế đóng hẳn, với
thời điểm là lúc đóng. Ví dụ ở kế hoạch: LONG 0,4 ở 100, bán 0,2 ở 100,24 lúc
giờ 4, phí 5 điểm cơ bản. Dòng `fill:partial` −0,010024 USDT chỉ xuất hiện lúc
đóng giờ 20. Từ giờ 4 tới giờ 20, số dư chưa trừ phí đó, còn dự phòng phí
thoát vẫn tính phí trên toàn bộ danh nghĩa.

Từ R2b:

- `sync()` ghi dòng `FEE` `fill:partial` một lần, tại thời điểm chốt, cùng lúc
  giải phóng ký quỹ phần chốt, và cộng nó vào số dư đã lưu. Đường giá trực tiếp
  gọi `sync()` cả sau bước chốt một phần, nên dòng được ghi ngay ở bước đó.
- Khi tất toán, đọc khoản phí đã trả theo tài khoản và mã lệnh ngay cả khi
  một trong hai cờ phí đã tắt sau lúc chốt. Không tạo thêm dòng phí lúc
  đóng và loại khoản đã trả khỏi phần chi phí còn lại trong `COSTS`.
  Đối chiếu cả biến động số dư với PnL từng lệnh. Chỉ so số dư với sổ
  có thể bỏ sót trường hợp cả hai cùng trừ trùng.
  Tổng FEE + COSTS + FUNDING của vị thế không đổi.
- Chỉ phí sàn được ghi sớm. Trượt giá của phần đã chốt vẫn là ước tính trong
  `COSTS` lúc đóng.
- `exit_cost_reserve_usdt(row, config, as_of_ms=, partial_fee_booked=)`: khi số
  dư đọc từ sổ và dòng phí chốt đã có trước `as_of_ms`, phần phí của dự phòng
  chỉ tính trên phần còn mở, `notional × (1 − released_fraction(row, as_of_ms))`.
  Phần trượt giá vẫn tính trên toàn bộ danh nghĩa vì chưa được ghi. Cùng giá
  và cùng mức phí, phí đã ghi cộng dự phòng còn lại bằng dự phòng ban đầu, nên
  `close_now` của `stress_state` không trừ phí phần chốt hai lần.
- Lỗ trong ngày UTC tính phí chốt vào ngày chốt, không phải ngày đóng.

Rollback: `PAPER_LEDGER_FEE_AT_PARTIAL=false` ghi phí chốt lúc đóng như trước và
giữ dự phòng trên toàn bộ danh nghĩa. `PAPER_LEDGER_FEE_PER_FILL=false` tắt cả
dòng FEE riêng.

## Đọc số liệu tài khoản từ sổ (ledger-reads-v1)

Từ `ledger-reads-v1`, sổ `paper_account_ledger` là nguồn của:

- **Số dư đã thực hiện** trong `equity_state` (sizing, equity, risk equity) và
  trong snapshot/dashboard: `balance(as_of_ms)`. Snapshot không truyền
  `now_ms` thì cộng mọi bút toán đã ghi, như cột số dư cũ.
- **Lỗ đã chốt trong ngày UTC** của bộ ngắt: `trading_pnl_between`, gồm
  PRICE_PNL, COSTS, FEE, FUNDING và các ADJUSTMENT trừ số dư mang sang.
- **Đỉnh số dư** của drawdown và bộ ngắt: `peak_balance`, cộng dồn theo từng
  lần tất toán (các bút toán cùng vị thế, cùng thời điểm được gộp trước), nên
  PnL gộp trước phí không tạo đỉnh giả. Đỉnh dùng giá trị lớn nhất của sổ,
  bảng vị thế cũ và đỉnh equity, nên không bao giờ thấp hơn trước.

Snapshot có thêm `balance_source` (`ledger` hoặc `positions`),
`ledger_reads_version` và `ledger_reconciled`.

Với tài khoản có số dư trước khi có sổ (bút toán `opening_balance`), thời điểm
trước bút toán đó vẫn đọc từ bảng vị thế như cũ, vì sổ chỉ có một dòng gộp.

Ký quỹ vẫn chỉ được giải phóng khi đóng vị thế lần cuối (bút toán RELEASE lúc
tất toán). Quy ước này giữ nguyên đến khi có mô hình giải phóng từng phần và
test riêng.

Rollback: `PAPER_ACCOUNT_FIGURES_FROM_LEDGER=false` đọc bảng vị thế như trước.

## R2a: số biết lúc quyết định và sổ sau điều chỉnh (13/12/2026)

`ledger-reads-v2`, `funding-settlements-v2`, `funding-schedule-v2`.

Sổ ghi hai thời điểm cho mỗi bút toán: lúc nó xảy ra (`occurred_at_ms`) và lúc
hệ thống biết nó (`known_at_ms`). Từ R2a, mọi phép đọc dùng cho quyết định nhận
`known_by_ms`:

- `balance(as_of_ms, known_by_ms)` (đã có), `trading_pnl_between(..., known_by_ms=)`
  và `peak_balance(..., known_by_ms=)` chỉ cộng bút toán đã biết trước mốc đó.
- `trade_outcomes(as_of_ms, known_by_ms)` cho từng lệnh đã tất toán: tổng tiền
  của lệnh (PRICE_PNL, COSTS, FEE, FUNDING và ADJUSTMENT không phải số dư mang
  sang), cờ `adjusted` khi có bút toán biết sau lúc tất toán.

Ví dụ ở phụ lục R2a: LONG đóng giờ 20 với +0,087493 USDT. Funding của sàn
tới giờ 27 thay ước tính, lệnh thành −0,023708 USDT, tức một lệnh thua. Đọc
với `known_by` giờ 21 vẫn thấy 100,087493 USDT; sổ sau điều chỉnh là 99,976292.

**Giá mark công bố sau, có nguồn.** `funding_rates` bỏ qua dòng lặp, nên một
kỳ đã lưu với rate mà chưa có mark thì trước đây không bao giờ có mark, và ước
tính đứng mãi. Nay `record_settlements` giữ mark tới sau, cùng rate, trong
bảng `funding_mark_supplements` (nguồn, lúc biết), không sửa dòng gốc.
`covered_settlements` dùng mark đó khi mọi nguồn khớp trong 0,05%. Hai mark
lệch nhau quá mức đó thành xung đột `mark_disagrees`: tiền giữ ước tính, còn
nghiên cứu (chỉ đọc rate) không tính xung đột này. Mark tới sau mà khớp mark đã
lưu thì không ghi gì.

### R2a phần 2 · Đồng hồ phát lại

Khi có `observe_at_ms`, `sync` dùng mốc đó để ghi thời điểm biết kết quả
và đối soát các lệnh đã đóng, kể cả khi không có lệnh mới. Chỉ dùng kỳ
sau lúc thoát khi kỳ đó đã tới và dữ liệu cùng giá mark đã được nhận.
Khi phát lại kho lịch sử, nạp dữ liệu theo đồng hồ phát lại. Dòng lưu
với thời gian nhập muộn sẽ giữ trạng thái ước tính cho đến mốc đó.

Với `ledger-reads-v3`, số dư, thống kê kết quả, chuỗi thua, lỗ ngày và
kiểm tra stress dùng các bút toán đã biết ở mốc xét. Thống kê hiện tại
không truyền mốc phản ánh các điều chỉnh mới nhất. `trade_outcomes` cộng
theo lệnh trong một truy vấn, chỉ trả lệnh đã có SETTLE. `closed_results`
bổ sung vị thế cũ chưa có sổ và trả lệnh mới nhất trước. Không ghi đè
PnL gốc trên vị thế. Ảnh chụp tài khoản không dựng lại lịch sử các giá
đánh dấu đã mất. Khi cần kiểm tra vị thế mở trong quá khứ, phát lại
chuỗi báo giá đến đúng thời điểm đó.

Rollback: revert PR này. Bảng mới chỉ được thêm; mã cũ không đọc nó. Tham số
`known_by_ms` mặc định `None` giữ cách đọc cũ. `PAPER_ACCOUNT_FUNDING_FROM_SETTLEMENTS=false`
vẫn tắt toàn bộ phần đối soát funding.

#### Đối soát theo lệnh cho hai nhánh

Dùng `account_ledger.trade_evidence(conn, account_id, as_of_ms=t, known_by_ms=t)`
để đọc các sự kiện đã biết lúc quyết định. Bỏ `known_by_ms` để lấy bản đã điều chỉnh
của cùng khoảng. Đây là truy vấn kiểm toán theo tài khoản, không gọi trên từng báo giá.
Mỗi dòng giữ khóa chống trùng `entry_id`, `account_id`, `paper_trade_id`, `kind`,
`leg`, `amount_usdt` có dấu, `occurred_at_ms`, `known_at_ms`, nguồn, metadata và
`reverses_entry_id`. Không tính số dư chuyển tiếp chưa gắn với lệnh.

Trong ca 2, ở giờ 21 dòng `FUNDING/estimate` là −0,009999861 USDT, trạng thái
`estimated`, lý do `awaiting_funding_reconciliation`. Sau giờ 27, dòng đó là
`reversed`. Khi cộng tiền vẫn giữ cả dòng gốc, dòng đảo dương và ba kỳ funding.
Các dòng đã ghi khác có trạng thái `booked`. Lý do chờ cho biết ước tính chưa được
đảo, không suy đoán nguyên nhân thiếu dữ liệu. So kết quả từng lệnh với phép tính
độc lập của nhánh, dung sai 0,000001 USDT. `observed_net_r` từ `paper_tracker`
vẫn là nhãn lúc đóng theo đơn vị R. Dùng `trade_outcomes` để báo cáo số USDT
điều chỉnh. Kiểm thử mẫu nằm trong `tests/test_r2a_reporting_clock.py`.

### Giai đoạn A · funding-settlements-v3

Khi phát lại, các bản funding cùng `received_ms` được kiểm tra cùng nhau
trước khi quyết toán. Hai dòng cùng kỳ trong một lần ghi cũng phải được
đối chiếu. Nếu mark, rate hoặc chu kỳ mâu thuẫn trong cửa sổ nắm giữ,
báo cáo giữ ước tính và ghi `funding_source_conflict`. Bộ kiểm tra đầu vào
vẫn từ chối ngay luồng phát lại có hai rate khác nhau cho cùng một kỳ.

Nếu đã quyết toán, lần đồng bộ nhận được mâu thuẫn ghi bút toán bù cho
từng khoản đã đo và cho bút toán đảo ước tính ban đầu. Sự kiện
`FUNDING_DISPUTED` lưu thời điểm nhận tin trong metadata và thời điểm xử lý
trong `created_at_ms`. Truy vấn với `known_by_ms` trước lúc nhận tin vẫn thấy
kết quả cũ. Đồng bộ lại hoặc mở lại SQLite không tạo thêm khoản bù.
Không tự chọn nguồn thắng khi còn tranh chấp.

Chạy `python -m pytest -q tests/test_a2_phase_a_funding.py` để tái hiện.

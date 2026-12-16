# P1.3b · Rủi ro mở và khôi phục (risk-exposure-v2)

`learning/portfolio/risk_exposure.py` chỉ đọc sổ paper, không đổi cổng hay vị thế nào.
`exposure(portfolio, conn, as_of_ms, gap_bps=50)` trả:

- **Theo chiều:** số vị thế, rủi ro cấp lúc vào (`entry_risk_usdt`), danh nghĩa lúc vào và danh nghĩa mở của phần còn lại, ký quỹ đang giữ (từ R4b, xem mục dưới).
- **Tỷ lệ ký quỹ:** ký quỹ đang giữ chia equity.
- **Tập trung:** tỷ trọng rủi ro và notional lớn nhất của một vị thế, cụm tương quan lớn nhất ghi lúc vào lệnh.
- **Cùng chiều với BTC:** số vị thế khác BTC cùng chiều với vị thế BTC đang mở (None khi không có BTC mở).
- **Thanh lý:** giá thanh lý isolated ước tính và khoảng cách tới mark, cờ SL nằm trước giá thanh lý.
- **Lỗ đuôi:** lỗ nếu mọi SL khớp xa thêm `gap_bps`, tính trên phần còn lại sau chốt một phần, trừ phí và trượt giá thoát.

Giới hạn nói thẳng:

- Bậc ký quỹ duy trì theo từng mã cần endpoint tài khoản mà paper không gọi, nên dùng một tỷ lệ cấu hình (`maintenance_basis = single_configured_rate`).
- Nhãn ngành chưa được thu, nên `sector_grouping = not_captured`. Không nhóm theo ngành.

## Tình huống đã thử (`tests/test_p13b_risk_recovery.py`)

- **Dừng giữa chừng:** sau mỗi bước k, tạo tiến trình mới trên cùng cơ sở dữ liệu rồi chạy tiếp. Lệnh, vị thế, sự kiện, sổ tiền, số dư, đỉnh equity và nhật ký cầu dao giống hệt lần chạy liên tục.
- **Phát lại trùng:** gửi lại cùng tín hiệu và cùng báo giá (cùng `update_id`) ở mỗi bước. Sổ không đổi.
- **Gap đồng loạt:** cả ba vị thế gap qua SL cùng lúc. Sổ tiền khớp số dư, tổng PnL trong sổ bằng tổng PnL vị thế, không còn vị thế mở.
- **Chốt một phần:** báo cáo chỉ tính phần còn lại.

Đã có từ trước và không lặp lại ở đây: thiếu mark chặn lệnh mới (`test_missing_marks_block_allocation_even_with_breaker_disabled`), cổng lỗ khi căng vẫn cho thoát (#109).

Rollback: module chỉ đọc, không ai gọi trong đường khớp; bỏ file là xong. Từ R4a, nó thật sự không ghi gì (xem mục dưới).

## R4a · Đọc báo cáo không ghi đỉnh vốn (`equity-peak-on-events-v2`)

Trước R4a, `equity_state` vừa tính vốn vừa ghi đỉnh mới vào `paper_equity_peaks` và
`paper_accounts.equity_high_water_mark_usdt`. Mọi nơi gọi nó đều ghi, kể cả báo cáo rủi ro
(`exposure`) và bảng tài khoản (`snapshot`). Bảng tài khoản còn gọi cầu dao ở chế độ ghi,
nên mở bảng có thể thêm dòng nhật ký cầu dao. Đỉnh là mốc của cầu dao drawdown, nên việc
có ai mở báo cáo hay không làm đổi được quyết định vào lệnh.

Sau R4a:

- `equity_state` chỉ đọc. Nó vẫn trả `equity_high_water_mark_usdt` gồm vốn hiện tại để cầu dao
  tính đúng, cùng `recorded_high_water_mark_usdt` là đỉnh đã ghi.
- Chỉ đường xử lý sự kiện ghi đỉnh, qua `observe_equity`. Có bốn chỗ gọi:
  - cuối mỗi bước xử lý giá (`update_with_live_prices`), tại mốc của bước;
  - cuối mỗi bước khớp theo nến (`update_active`), tại mốc của bước (thêm ở bản v2, xem dưới);
  - cổng dữ liệu trước khi khớp lệnh vào (`entry_data_gate`);
  - lúc cấp vốn (`allocate`).
- Cả bốn cùng dùng `record_equity_peak`: không ghi khi thiếu giá đánh dấu, không kéo đỉnh xuống.
- `snapshot` gọi cầu dao với `record=False`, nên không đổi trạng thái hay nhật ký cầu dao.

Vì sao ghi ở cuối mỗi bước: trước R4a, bộ phát lại hai tài khoản và vòng chạy thật đều gọi
`snapshot` sau mỗi bước (vòng scanner trong `learning/pipeline.py` gọi `active_board` sau
`update_active`), nên đỉnh đã được ghi theo từng bước. Ghi đỉnh ngay trong bước giữ nguyên kết quả
đó, nhưng không còn phụ thuộc vào việc đọc.

### Sửa sau review độc lập của PR #121 (v2)

Bản đầu (v1) ghi rằng đường khớp theo nến không đổi và cầu dao chỉ có thể chặt hơn. Điều đó sai.
Trên đường nến, đỉnh trước đây được ghi nhờ `active_board` gọi `snapshot` mỗi chu kỳ. v1 bỏ việc
ghi khi đọc nhưng không thêm điểm ghi trên đường nến, nên cầu dao lỏng hơn: với ngưỡng 1%, lệnh
lên tới giá đóng 103,5 rồi về 98,6 cho drawdown 0,767% (không chặn) thay vì 1,819% (chặn
`DRAWDOWN_LIMIT`). Bản v2 ghi đỉnh ở cuối mỗi `update_active`, theo mốc của bước, và cho lại đúng
1,819% với `DRAWDOWN_LIMIT`.

Lỗi khi ghi đỉnh cuối bước. Lần ghi này chạy trên kết nối riêng, sau khi bước đã chốt sổ (và sau
`portfolio.sync`, để giá trị vốn gồm cả vị thế vừa đóng). Ở v1, nếu SQLite báo `database is locked`
thì lỗi văng ra: sổ đã có `PARTIAL_OPEN` và `PARTIAL_TP` nhưng bên gọi mất danh sách chuyển trạng
thái và `audit.after_match` bị bỏ qua. Từ v2:

- lỗi SQLite (`sqlite3.Error`) khi ghi đỉnh cuối bước không văng ra. Bước vẫn trả kết quả đủ, và
  `audit.after_match` vẫn chạy;
- kết quả của bước có thêm `equity_peak`. Khi lỗi, mục này có `reason="write_failed"`, thông báo
  lỗi và số đỉnh đang chờ; một dòng cảnh báo được ghi vào log;
- đỉnh lỡ không bị bỏ. Nó nằm trong hàng chờ của tài khoản cùng mốc thời gian của bước. Lần quan sát
  vốn kế tiếp ghi nó trước: cổng vào lệnh và cấp vốn ghi trong giao dịch đang giữ khóa của bước, nên
  cầu dao đã thấy đỉnh này trước khi quyết lệnh mới; cuối bước sau ghi và xóa nó khỏi hàng chờ sau
  khi giao dịch chốt. Ghi lặp không đổi gì vì chỉ giữ giá trị lớn nhất;
- lỗi không phải của cơ sở dữ liệu (bug) vẫn văng ra.

Vì sao không ghi đỉnh chung giao dịch với bước: vốn phải tính sau `portfolio.sync`, mà `sync` mở giao
dịch riêng. Gộp cả hai vào một giao dịch phải viết lại luồng đồng bộ, rộng hơn phạm vi sửa này.

Giới hạn còn lại: hàng chờ nằm trong bộ nhớ của tiến trình. Nếu tiến trình dừng khi còn đỉnh chờ,
đỉnh đó mất; khi đó cầu dao có thể lỏng hơn cho tới đỉnh kế tiếp. Log cảnh báo cho biết điều này
đã xảy ra.

Kiểm thử:

- `tests/test_r4a_read_only_exposure.py`: `exposure` và `snapshot` chạy được trên kết nối
  `PRAGMA query_only=ON`; chạy ba cách (không xem, xem một lần, xem sau mỗi bước), cộng một lần khởi
  động lại, cho cùng sổ, đỉnh, nhật ký cầu dao và quyết định vào lệnh; đối chứng dương trên đường giá;
  thiếu giá đánh dấu thì không ghi đỉnh, và phát lại không kéo đỉnh xuống.
- `tests/test_r4a_review_candle_path.py` (Agent 2 viết): đường nến ghi đỉnh 101,0713 và cầu dao chặn;
  lỗi ghi đỉnh cuối bước không che bước đã chốt.
- `tests/test_r4a_candle_peak_fix.py`: đường nến cho cùng bảng đỉnh dù có đọc bảng hay không; đối chứng
  dương (cầu dao chặn) và âm (giá không vượt giá vào thì không có đỉnh, cầu dao cho vào); lỗi ghi ở
  bước nến hay bước giá đều cho bảng đỉnh cuối cùng giống hệt lần chạy không lỗi, và bên gọi vẫn
  nhận đủ kết quả; đỉnh chờ được ghi trước quyết định vào lệnh kế tiếp; lỗi không phải SQLite vẫn văng ra.

Quay lui: hoàn tác commit. Bảng và cột không đổi, nên không cần chuyển dữ liệu.

## R4c · Đỉnh vốn bền qua lỗi ghi và khởi động lại (`equity-peak-on-events-v3`)

Ở v2, khi lần ghi đỉnh cuối bước lỗi, đỉnh chỉ nằm trong hàng chờ trong bộ nhớ. Tiến trình dừng là
mất. Phụ lục A của `docs/reviews/agent-trao-doi.md` tái hiện: nến 3 đóng 103,5 cho đỉnh 101,071295
tại `1700014400000`; lần ghi lỗi `database is locked`; tiến trình mới xử lý nến 4 (đóng 98,6) chỉ còn
đỉnh 100,209266, sụt 0,9739%, cầu dao 1% cho mở mới. Ba ca còn lại cho 1,8185% và chặn.

Không tính lại đỉnh cũ sau khi khởi động lại: tại mốc của nến 3, `equity_state` đọc nến có
`event_time <= as_of - khung`, trong đó có nến 4 vừa lưu, cùng giá trực tiếp và chi phí hiện tại.
Kết quả là vốn dưới 100, tức dựng đỉnh cũ từ giá mới
(`test_the_missed_peak_cannot_be_recomputed_from_later_prices`).

Sau R4c:

- đỉnh cuối bước được ghi trong chính giao dịch ghi cuối của bước, đang giữ khóa ghi
  (`observe_step_equity`). Đường nến ghi trong giao dịch của `sync`
  (`portfolio.sync(observe_at_ms=now)`). Đường giá ghi cuối giao dịch khớp lệnh, hoặc trong `sync`
  khi bước có khớp hay thoát. Khi đã giữ khóa, SQLite không trả `database is locked` nữa;
- nếu lần ghi đỉnh vẫn lỗi SQLite, chỉ phần ghi đỉnh bị hoàn tác (`SAVEPOINT`). Đỉnh được lưu vào
  `paper_equity_peak_evidence` (tài khoản, mốc, giá trị đã tính tại bước, lỗi) trong cùng giao dịch,
  nên còn sau khi khởi động lại và đi cùng bước khi bước bị hoàn tác. Kết quả bước vẫn có
  `equity_peak.reason="write_failed"` và `kept=true`;
- `equity_state` đọc đỉnh từ cả `paper_equity_peaks` và bằng chứng, nên cầu dao và báo cáo chỉ đọc
  thấy đỉnh ngay khi nó được lưu;
- lần quan sát vốn kế tiếp (cổng vào lệnh, cấp vốn, cuối bước sau) nhập bằng chứng vào
  `paper_equity_peaks` với đúng mốc và giá trị đã lưu. Cuối bước xóa các dòng đã nhập
  (`flushed`). Nhập lặp không đổi gì vì chỉ giữ giá trị lớn nhất;
- khi bằng chứng chưa nhập được, cầu dao chặn mở mới với lý do `EQUITY_PEAK_UNRECONCILED`. Thoát
  và giảm vị thế không qua cổng này nên vẫn chạy;
- nếu ghi cả đỉnh lẫn bằng chứng đều lỗi trong giao dịch đang giữ khóa (lỗi đĩa), lỗi văng ra và
  giao dịch của bước bị hoàn tác, không ghi nửa chừng. Lỗi không phải SQLite vẫn văng ra.

Nâng cấp: `initialize_schema` tạo `paper_equity_peak_evidence` bằng `CREATE TABLE IF NOT EXISTS`, nên
cơ sở dữ liệu cũ tự có bảng khi khởi động. Quay lui: hoàn tác commit. Mã cũ bỏ qua bảng này; nếu còn
dòng chưa nhập, chạy một bước trên bản mới trước khi quay lui, hoặc chấp nhận mất các đỉnh đó.

Giới hạn còn lại của R4c (đã xử lý ở R4d bên dưới): trên đường nến, `write_evaluation` chốt từng
lệnh trước `sync`. Nếu tiến trình dừng, hoặc `BEGIN` của `sync` hết `busy_timeout`, giữa hai bước
đó thì bước nến không có lần quan sát nào và không có bằng chứng.

Kiểm thử: `tests/test_r4c_peak_restart.py` (phụ lục A, bốn tổ hợp lỗi ghi × khởi động lại bằng tiến
trình mới) và `tests/test_r4c_durable_peak_edges.py` (đường giá qua khởi động lại; chờ đối soát chặn
mở mới nhưng vẫn cho thoát, rồi cho qua khi dưới ngưỡng; hoàn tác; phát lại trùng; nhiều tài khoản;
báo cáo chỉ đọc không ghi; không tính lại từ giá mới).

## R4d · Dừng giữa ghi nến và `sync` (`equity-peak-on-events-v4`)

Ca 1 của bàn giao 13/12: ba nến đầu của phụ lục A, nến 3 đã ghi giá 103,5, tiến trình dừng ngay trước
`sync(observe_at_ms=1700014400000)`. Tiến trình mới xử lý nến 4 trên cùng SQLite: trên main
`5dc3114` đỉnh chỉ còn 100,209266, sụt 0,9739%, cầu dao 1% cho mở mới
(`tests/test_r4d_restart_gap.py`). Lượt chạy không dừng cho 101,071295 tại mốc đó, sụt 1,8185%, chặn.

Sau R4d:

- trước khi ghi gì, bước nến lưu một dấu (tài khoản, mốc của bước) vào `paper_equity_step_marks`
  trong giao dịch riêng. Nếu `BEGIN` của giao dịch này bị khóa, bước dừng trước khi ghi đánh giá nào;
- `sync(observe_at_ms=mốc, closes_step=True)` xóa dấu ngay đầu giao dịch kết thúc bước, cùng giao
  dịch ghi mở, đóng và đỉnh (hoặc bằng chứng R4c). Nhờ vậy cổng mở mới trong chính bước đó, kể cả khi
  chạy theo giờ thật, không bị dấu của bước đang chạy chặn; giao dịch hỏng thì dấu còn nguyên. Bước
  chạy trọn không để lại dấu;
- còn dấu nghĩa là bước đã dừng sau khi ghi và trước khi quan sát vốn. Bước nến kế tiếp chạy lại
  từng bước dừng theo thứ tự, tại đúng mốc của nó: nến được đọc theo cùng quy tắc đánh giá (đóng
  trước mốc ít nhất `candle_close_grace_ms`), giá đánh dấu chỉ lấy nến đóng trong giới hạn đó. Nến lưu
  sau khi dừng (nến 4, đóng đúng tại mốc) không lọt vào đỉnh của bước cũ. Chạy lại không ghi thêm
  bút toán vì đánh giá và `sync` vốn lặp được;
- khi còn dấu cũ hơn mốc sự kiện, cầu dao chặn mở mới với lý do `EQUITY_PEAK_UNRECONCILED`, như bằng
  chứng chưa nhập. Bước tại đúng mốc của dấu không bị chính dấu đó chặn. Thoát và giảm vị thế không qua
  cổng này. Dấu của tài khoản khác không ảnh hưởng.

Nâng cấp: `initialize_schema` tạo bảng bằng `CREATE TABLE IF NOT EXISTS`. Quay lui: hoàn tác commit;
mã cũ bỏ qua bảng. Nếu còn dấu, chạy một bước nến trên bản mới trước khi quay lui.

Giới hạn còn lại: (1) nếu nến đóng trong khoảng `candle_close_grace_ms` trước mốc đã có trong lần chạy
gốc, lần chạy gốc có thể đã dùng nó làm giá đánh dấu, còn lần chạy lại thì không; đỉnh khôi phục khi đó
có thể khác đỉnh gốc, nhưng chỉ dùng dữ liệu đóng trước mốc. (2) Trong lúc còn dấu, đường giá vẫn ghi
đỉnh từ giá trực tiếp của các lệnh khác; lệnh nến dừng dở giữ giá đánh dấu đã ghi. (3) Một bước nến
đang chạy cũng là dấu đang mở, nên cổng của sự kiện có mốc muộn hơn bước đó (nếu chạy song song) chặn
mở mới cho tới khi bước xong. Mỗi bước nến thêm một giao dịch ngắn.

Kiểm thử: `tests/test_r4d_restart_gap.py` (ca 1 bằng tiến trình mới) và `tests/test_r4d_step_marks.py`
(bước chạy trọn không để dấu; chặn có lý do trước khi chạy lại; khớp lượt không dừng về đỉnh, sổ và
lệnh; dừng hai lần liên tiếp; lần chạy lại cũng dừng; `BEGIN` bị khóa; nhiều tài khoản). Ba test cũ `test_learning_pipeline`
(khoảng trống dữ liệu), `test_live_prices` và `test_paper_recovery` giữ việc bước đang chạy không tự chặn
mở mới của chính nó.

## R4b · Ký quỹ và danh nghĩa sau chốt một phần (`risk-exposure-v2`)

Trước R4b, báo cáo theo chiều cộng ký quỹ và danh nghĩa ghi lúc vào lệnh. Sau khi chốt một nửa,
tài khoản chỉ còn giữ 1,1 USDT ký quỹ nhưng báo cáo vẫn ghi 2,2 và danh nghĩa 40. Ký quỹ theo chiều
khi đó không khớp `reserved_margin_usdt` của tài khoản, còn tỷ lệ ký quỹ thì đã dùng số đúng.

Sau R4b, mọi con số của một vị thế dùng cùng một tỷ lệ phần còn lại, biết tại thời điểm hỏi
(`margin_release.released_fraction`), nên một lần đọc trước giờ chốt vẫn thấy cả vị thế:

| Trường | Ý nghĩa |
| --- | --- |
| `remaining_quantity` | khối lượng còn lại |
| `entry_margin_usdt` / `held_margin_usdt` | ký quỹ lúc vào / ký quỹ đang giữ (`margin_release.held_margin`) |
| `entry_notional_usdt` / `remaining_entry_notional_usdt` | danh nghĩa lúc vào / phần còn lại theo giá vào |
| `open_notional_usdt` | khối lượng còn lại nhân giá đánh dấu |
| `entry_risk_usdt` | rủi ro cấp lúc vào, giữ nguyên để đối chiếu hạn mức |

Theo chiều có `entry_risk_usdt`, `entry_notional_usdt`, `open_notional_usdt` và `margin_usdt` (ký quỹ
đang giữ). Hai khóa cũ `open_risk_usdt` và `notional_usdt` bị bỏ vì tên không nói rõ là số lúc vào.
Tỷ trọng danh nghĩa lớn nhất tính trên danh nghĩa mở. Giá thanh lý ước tính dùng khối lượng còn lại
và ký quỹ đang giữ; khi cả hai cùng giảm một tỷ lệ thì giá không đổi.

Khi tắt nhả ký quỹ (`PAPER_ACCOUNT_RELEASE_MARGIN_ON_PARTIAL=false`), ký quỹ báo cáo giữ nguyên như
tài khoản, khối lượng vẫn là phần còn lại.

Phí thoát của phần đã chốt không bị trừ hai lần: vốn chưa trừ phí đó cho tới khi tất toán, còn
khoản dự phòng phí thoát tính trên toàn bộ danh nghĩa. Kiểm tra bằng cách đóng phần còn lại tại
đúng giá đánh dấu: `close_now` bằng số dư sau tất toán trong sai số phí của phần còn lại.

Kiểm thử ở `tests/test_r4b_partial_margin.py`, cả LONG và SHORT: chốt 50% và 25%, đọc trước giờ chốt,
không chốt, tắt nhả ký quỹ, giá thanh lý, và đối chiếu `close_now`.

Không đổi: cổng vào lệnh, hạn mức, sổ tiền. Module vẫn chỉ đọc. Quay lui: hoàn tác commit.

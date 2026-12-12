# P1.3b · Rủi ro mở và khôi phục (risk-exposure-v2)

`learning/risk_exposure.py` chỉ đọc sổ paper, không đổi cổng hay vị thế nào.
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

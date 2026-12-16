# Hiệu quả sử dụng vốn theo mức vốn (capital-efficiency-v1, giai đoạn A)

`learning.research.capital_efficiency.capital_efficiency_report(events, contract, levels, output_directory=...)`
phát lại cùng một luồng sự kiện cho từng mức vốn (mặc định 2, 10, 50, 100 USDT). Chỉ
`portfolio.initial_balance_usdt` thay đổi; đòn bẩy, giới hạn rủi ro, quy tắc cấp vốn và
mô hình giữ nguyên. Mỗi mức có báo cáo cho cả `baseline` và `candidate`
(`branch_efficiency`). Báo cáo chỉ đọc kết quả phát lại và sổ SQLite tạm của nhánh,
không đổi kết quả tài chính: `ledger_hash`, `metrics` và các cột cũ của đường vốn giống
hệt trước khi thêm báo cáo.

| Khối | Nội dung |
|---|---|
| `available` | số dư đã chốt, equity, số dư tự do (`risk_equity - ký quỹ`), phí thoát dự phòng của vị thế mở, phần còn dùng được sau dự phòng (thấp nhất, bình quân theo thời gian, cuối kỳ), đỉnh ký quỹ và % vốn |
| `occupied` | ký quỹ x giờ theo từng phần `RESERVE`/`RELEASE` (R6), tỷ lệ chiếm dụng so với vốn x thời gian quan sát, giờ giữ vị thế (tổng, bình quân, lâu nhất) |
| `liquidity` | tỷ lệ khớp so với khối lượng yêu cầu, số lệnh bị giới hạn bởi độ sâu (`depth_cap_notional_usdt` < notional yêu cầu), trần hợp đồng, số lệnh chỉ hụt do làm tròn và phần chưa xác định; xem [cách phân loại và tính cận dưới vốn](PAPER_10_EXECUTION_FLOOR.md) |
| `allocation` | số cơ hội, số được cấp vốn, tỷ lệ cấp vốn, trạng thái cơ hội và lý do từ chối (`trạng_thái:lý_do`) |
| `sides`, `long_minus_short` | các số trên tách LONG và SHORT, cộng đỉnh rủi ro mở theo chiều, và chênh lệch LONG trừ SHORT |
| `reconciliation` | tiền khớp sổ (R2a), ký quỹ nhả không vượt và nhả đủ sau chốt một phần, đọc lại sổ sau khi mở lại cơ sở dữ liệu (khởi động lại) cho cùng số dư và cùng kết quả từng lệnh |

`reconciliation.ok` là sai khi một trong ba phép đối soát sai; `report["reconciled"]` chỉ
đúng khi mọi mức và mọi nhánh đều khớp. Không tìm thấy sổ của nhánh thì phép khởi động
lại ghi `checked = false` và đối soát thất bại. Khi phát lại không có giao dịch,
báo cáo vẫn mở SQLite ở chế độ chỉ đọc theo `account_id` của cấu hình đã khóa,
xác nhận vốn ban đầu, số dư, danh sách vị thế rỗng và không có bút toán. Nếu gọi
`branch_efficiency` riêng cho sổ rỗng, truyền cả `account_id` và `database_path`.

Mỗi mức có `coverage` kèm lý do chặn từ báo cáo phát lại. Nếu đối soát vốn
không đạt, thêm `capital_reconciliation_failed` và giữ
`eligible_for_economic_evidence=false`. Đối soát thành công chỉ áp dụng cho
lần phát lại hiện tại. Mỗi lô khởi tạo sổ mới, không cộng kết quả thành một phiên.

Để có các số trên, mỗi điểm của `equity_curve` trong `replay_portfolios` có thêm
`free_balance_usdt`, `exit_cost_reserve_usdt`, `long_open_risk_usdt`,
`short_open_risk_usdt` (lấy từ `snapshot`, nay có `open_exit_cost_reserve_usdt`).

Giới hạn: chỉ đo trên dữ liệu phát lại được cấp; lệnh thiếu độ sâu dưới mức tối thiểu
được ghi theo lý do mà đường cấp vốn trả về (thường là `below_min_notional`), không tách
thành một lý do độ sâu riêng.

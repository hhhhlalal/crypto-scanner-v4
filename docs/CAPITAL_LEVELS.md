# P1.3c · So các mức vốn (capital-levels-v1)

`learning/capital_levels.py` có hai phép kiểm, đều chỉ đọc và không đổi đòn bẩy.

## Rổ chia đều: `basket_leg_check(capital, prices, rules_by_symbol, gross=1)`

Chia `vốn × gross` đều cho các mã, làm tròn xuống theo bước lượng của hợp đồng, dùng rule mà người gọi đưa vào cho đúng thời điểm đó. Một chân chỉ giao dịch được khi lượng sau làm tròn đạt `min_quantity` và `min_notional`. Mã không có rule được ghi `missing_rules`, không bao giờ coi là giao dịch được.

Báo cáo gồm số chân giao dịch được, lý do từng chân bị loại, độ lệch do làm tròn, gross thực giữ so với gross mục tiêu và vốn nhỏ nhất để mọi chân qua mức tối thiểu ở cùng gross (`None` khi thiếu rule).

Ví dụ trong test: 100 USDT, 20 mã, gross 1 lần cho mỗi chân 5 USDT. Ở giá 100 và bước 0,001, cả 20 chân vừa chạm min notional 5 USDT. Ở giá 3 và bước 1 hợp đồng, mỗi chân làm tròn còn 3 USDT nên không chân nào qua, cần ít nhất 120 USDT.

## Cùng sổ, nhiều mức vốn: `compare_capital_levels(events, contract, levels, output_directory=...)`

Chạy bộ phát lại danh mục có vốn một lần cho mỗi mức, cùng sự kiện, chi phí và giới hạn. Chỉ `portfolio.initial_balance_usdt` thay đổi. Mức mặc định của hợp đồng (100 USDT) luôn có mặt. Mỗi mức báo lãi ròng USDT, lợi suất, drawdown, số lệnh được cấp vốn, chi phí, các lý do từ chối, trạng thái cơ hội và đối soát tiền.

Trên fixture một lệnh TP (rule min notional 20 USDT): 5 USDT bị `REJECTED_EXCHANGE_RULES`, còn 50, 100 và 1000 USDT cùng cấp vốn với lợi suất khoảng 1,63% vì rủi ro tính theo phần trăm vốn.

Giới hạn: rule hợp đồng lịch sử không có trên data.binance.vision, nên người gọi phải đưa rule đã thu kèm nguồn và thời điểm. Module không tự lấy rule.

Rollback: module chỉ đọc, không nằm trong đường khớp; bỏ file là xong.

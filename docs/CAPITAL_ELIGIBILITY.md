# Điều kiện cấp vốn paper (capital-eligibility-v1, P0.5)

Ca C6 trong kế hoạch nâng cấp: tín hiệu scalp không có rule contract và báo giá
không có khối lượng bid/ask vẫn được tài khoản paper cấp 44 USDT danh nghĩa.

Từ `capital-eligibility-v1`, trước khi tính kích thước lệnh, tài khoản kiểm tra:

| Lý do | Điều kiện |
|---|---|
| `missing_exchange_rules` | `exchange_rules_json` không có `quantity_step` dương |
| `missing_fill_side_depth` | không có độ sâu phía khớp: `ask_depth_notional_at_signal` cho LONG, `bid_depth_notional_at_signal` cho SHORT |

Thiếu một trong hai thì vị thế được ghi với
`allocation_status = RESEARCH_ONLY_MISSING_INPUTS`, `execution_reason` là các lý
do nối bằng dấu phẩy, sự kiện `POSITION_RESEARCH_ONLY` và một bút toán `REJECT`
số tiền 0 trong sổ tiền. Tracker vẫn theo dõi tín hiệu đến khi đóng, nên dữ liệu
nghiên cứu không bị mất, nhưng tài khoản không có PnL từ tín hiệu đó.

Snapshot tài khoản đếm riêng `research_only_positions` và
`exchange_rule_rejected_positions`: thiếu dữ liệu khác với bị sàn từ chối vì
min notional hay bước lượng.

Cổng nằm trong `allocate`, nên áp dụng giống nhau cho đường báo giá trực tiếp và
đường đồng bộ theo nến.

## Đồng hồ nến 1m của scalp (capital-eligibility-v2, R5)

Với tín hiệu scalp có ghi nến 1m/5m, cổng thêm một lý do khi nến 1m bắt buộc
chưa đóng lúc quyết định (`1m_candle_not_closed`), đã có nến 1m mới hơn đóng tại
mốc lấy dữ liệu (`stale_1m_candle`) hoặc không có khung 1m (`missing_1m_candle`).
Nến 5m hợp lệ không thay được nến 1m. Chi tiết và mốc thời gian ở
[SCALP_CLOCKS.md](SCALP_CLOCKS.md). Kết quả có thêm `clock_enforced` và
`fine_1m_age_ms`. Rollback riêng: `PAPER_ACCOUNT_REQUIRE_CLOSED_1M=false`.

## Rule hợp đồng biết tại lúc quyết định (capital-eligibility-v3, giai đoạn A)

Cổng dùng cùng tiêu chuẩn R9 (`replay_inputs.rule_at`) tại mốc quyết định
`signal_decided_at_ms` (không có thì `created_at_ms`). Rule chỉ được dùng để cấp
vốn khi đủ `quantity_step`, `price_tick`, `min_quantity`, `min_notional`,
`contract_size` dương, có `source`, `event_ms`, `received_ms`, `effective_at_ms`
và đã nhận, đã hiệu lực trước hoặc đúng lúc quyết định. Lý do từ chối:

| Lý do | Khi nào |
|---|---|
| `missing_exchange_rules` | không có rule hoặc không có `quantity_step` |
| `incomplete_exchange_rules` | thiếu trường số, nguồn hoặc mốc |
| `exchange_rules_not_known_at_decision` | rule nhận hoặc hiệu lực sau lúc quyết định |
| `expired_exchange_rules` | `valid_until_ms` ≤ lúc quyết định |
| `conflicting_exchange_rules` | các quan sát `observations` khác nhau hoặc khác rule chính |
| `missing_decision_time` | tín hiệu không có mốc quyết định |

Rule chỉ có `quantity_step` (ví dụ 0,01 ở giá 100) bị chặn ở mọi mức vốn, LONG lẫn
SHORT. Cơ hội vẫn được ghi là `filled_not_funded` với dòng REJECT và lý do trong
sổ, không có vị thế. `min_quantity` và `min_notional` vẫn chặn sau khi làm tròn
khối lượng (`REJECTED_EXCHANGE_RULES`). Kết quả có thêm `rule_fields`,
`rules_received_ms`, `rules_effective_at_ms`, `rules_as_of_ms`.

**Độ sâu.** Khi tín hiệu có quan sát sổ lệnh (`order_book_observed_at_ms`) mà phía
khớp không có độ sâu (không có notional lẫn mức giá trong ladder), khớp lệnh paper không lấy báo giá lúc khớp thay vào nữa:
lý do `missing_fill_side_depth`. Đường scalp trực tiếp không chụp sổ lệnh lúc tín
hiệu, nên vẫn dùng độ sâu của báo giá khớp như trước.

## Danh tính hợp đồng và chế độ tương thích (A.1)

Dùng `PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=true` cho lượt nghiệm thu.
`DataCollector._market_execution_rules` ghi giờ máy lúc thấy bộ metadata
làm mốc biết và hiệu lực ước tính. Bộ thu thử tải lại sau 12 giờ, quy tắc
hết hạn sau 24 giờ. Không có thời điểm sửa quy tắc thực tế từ sàn trong lô này.

| Lý do | Điều kiện |
|---|---|
| `exchange_rules_missing_identity` | Thiếu tên sàn hoặc mã để đối chiếu |
| `exchange_rules_wrong_exchange` | Quy tắc thuộc sàn khác |
| `exchange_rules_wrong_symbol` | Sai hợp đồng |
| `exchange_rules_wrong_contract_type` | Khác loại thị trường hoặc kỳ hạn |
| `exchange_rules_unidentified_contract` | Không xác định được danh tính, cờ loại mâu thuẫn hoặc tài sản thanh toán không khớp |

Trong #178, bộ thu giữ các cờ phân loại của CCXT. Nếu `contractSize` không
hợp lệ, hệ số ở bản ghi đầu vào vẫn thiếu. Không cấp vốn theo quy tắc đó
khi bật kiểm tra chặt. Các tín hiệu bị từ chối vẫn được ghi để nghiên cứu.

`PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=false` cho phép một số dữ liệu thiếu
theo hành vi cũ. Sai sàn, sai mã, sai loại hoặc danh tính mâu thuẫn vẫn chặn
cấp vốn khi có bằng chứng, kể cả khi đồng thời thiếu nguồn hoặc bước lượng.
Khi kiểm tra rổ, truyền rõ `exchange`. Kết quả `venue_checked=false` chưa xác
nhận sàn giao dịch.

Các test có fixture dựng trước cổng này chạy ở chế độ rollback qua danh sách
trong `tests/conftest.py`; chúng đồng thời là bằng chứng rằng rollback giữ nguyên
hành vi cũ. Test của cổng mới ở `tests/test_p05b_capital_eligibility.py`.

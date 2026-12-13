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

## Rollback

`PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=false` quay về hành vi cũ. Kết quả vẫn
liệt kê lý do thiếu dữ liệu với `enforced = false`.

Các test có fixture dựng trước cổng này chạy ở chế độ rollback qua danh sách
trong `tests/conftest.py`; chúng đồng thời là bằng chứng rằng rollback giữ nguyên
hành vi cũ. Test của cổng mới ở `tests/test_p05b_capital_eligibility.py`.

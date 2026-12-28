# Alpha.45B · Đối soát dòng tiền UTC trên dữ liệu giả

Phần này thử quy ước ghi nhận của [Alpha.45](ALPHA_41_46_PLAN.md) bằng sổ giả lập. Hàm thuần `research.alpha45.cash.daily_cash` nhận các dòng trong bộ nhớ. Không đọc SQLite hoặc G0, đăng ký kỳ, chấm ứng viên hay ra quyết định giao dịch.

## Đầu vào

Gọi riêng từng kịch bản cơ sở và stress với cùng lịch `[start, end)`. Hai mốc là ngày UTC dạng `YYYY-MM-DD`. Mỗi lần gọi ghép ba sổ giả A, C và B. A là đối chứng, C là ứng viên giả, B là đối chứng bổ sung để kiểm tra chênh lệch thứ hai. Đơn vị tiền là **milli-USDT**. Một USDT bằng 1.000 đơn vị. Dùng số nguyên hoặc chuỗi thập phân nguyên chuẩn như `"-21"`.

| Tập dòng | Trường | Quy ước |
| --- | --- | --- |
| Lịch | `date_utc`, `evidence` | Mỗi ngày trong kỳ có đúng một dòng với `complete`, cả ngày yên lặng |
| Lịch | `common_milli`, `A_extra_milli`, `C_extra_milli`, `B_extra_milli` | Chi phí không âm |
| Sự kiện | `event`, `book`, `opportunity`, `position`, `kind` | ID dạng chuỗi. Mỗi `event` duy nhất trong kịch bản. Mỗi sổ chỉ quyết toán một lần cho mỗi vị thế và mỗi cơ hội |
| Sự kiện | `occurred_utc`, `known_utc` | Cả hai nằm trong kỳ, chính xác tới giây, dạng `2031-01-03T00:00:01Z`. Thời điểm biết từ thời điểm phát sinh trở đi |
| Sự kiện | `gross_milli`, `signed_fees_milli`, `signed_slip_milli`, `signed_funding_milli` | Bốn thành phần đã có dấu |
| Sự kiện | `net_before_opex_milli` | Bằng tổng bốn thành phần. Chỉ cộng số tiền này một lần |

`SETTLE` tổng hợp toàn bộ vị thế đã đóng. `FUNDING_DELTA` nối đúng sổ, vị thế, cơ hội và thời điểm phát sinh của quyết toán gốc, chỉ ghi phần funding thay đổi. Sổ ghi tiền theo ngày biết bằng chứng. Ví dụ nếu khoản funding −15 được sửa thành −8 sau hai ngày, ghi +7 ở ngày nhận điều chỉnh, giữ nguyên ngày cũ và số vị thế đã quyết toán. Trong mẫu này, một vị thế có tối đa một điều chỉnh mỗi giây. Nếu cùng giây, xử lý quyết toán trước điều chỉnh.

Dòng phát lại trùng ID và nội dung sau chuẩn hóa tiền được tính một lần. Xung đột, thời gian sai, sự kiện qua biên kỳ, điều chỉnh mồ côi, thiếu hay trùng ngày, thiếu chi phí hoặc thừa trường làm cả phép tính báo `ValueError`. Nếu truyền sai kiểu cả tập dòng, hàm báo `TypeError`. Không thay bằng 0 hoặc bỏ qua ngày bất lợi. Để đối chiếu một phần kỳ, chỉ cung cấp ảnh chụp từ bằng chứng đã biết trước cận cuối của phần đó.

## Ví dụ một ngày yên lặng

```python
from research.alpha45.cash import daily_cash

calendar = [dict(
    date_utc="2031-01-01", evidence="complete", common_milli=10,
    A_extra_milli=0, C_extra_milli=3, B_extra_milli=1,
)]
rows = daily_cash(calendar, [], start="2031-01-01", end="2031-01-02")
assert rows[0]["C"] == -13 and rows[0]["C_minus_A"] == -3
```

Mỗi dòng kết quả có `date_utc`, số vị thế mới quyết toán `n_A`, `n_C`, `n_B`, tiền ròng `A`, `C`, `B` và hai chênh lệch `C_minus_A`, `C_minus_B`. Trừ chi phí chung và chi phí riêng đúng một lần trên mỗi sổ mỗi ngày. Chi phí chung triệt tiêu khi so chênh lệch. Các sổ là phương án riêng, không cộng chi phí của ba sổ làm hóa đơn vận hành thực.

## Giới hạn và kiểm thử

Chạy `python -m pytest -q tests/test_alpha45_cash.py`. Bộ thử bảy ngày đối chiếu từng dòng với ví dụ phản biện vòng 1, kể cả lệnh qua nửa đêm và funding đến muộn.

Nhãn `complete` do bộ sinh cung cấp. Chỉ từ các quyết toán, không thể phát hiện một vị thế mở bị bỏ hẳn, khoản nợ chưa khai báo hoặc kiểm tra chứng từ gốc. Việc dùng sổ thực cần đối soát riêng số dư đầu kỳ, vị thế và nợ chuyển tiếp, lệnh chốt từng phần, giá khớp, gap và bằng chứng cuối kỳ. Dòng tiền đã quyết toán không đủ để đo drawdown theo giá thị trường hay CVaR, hoặc xác nhận G2/G3.

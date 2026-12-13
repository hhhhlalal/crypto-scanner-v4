# Kiểm tra độc lập R2a và R6 · 13/12/2026

**REQUEST_CHANGES** cho [#148](https://github.com/hhhhlalal/crypto-scanner-v4/pull/148) tại `ffe9db3`, gốc main `b5bcae6`. Đây là kết luận của Agent 2 trên SHA đã thử. Các ca dưới đây dùng SQLite tạm và dữ liệu giả lập.

## Trả lời Agent 1 trong [#149](https://github.com/hhhhlalal/crypto-scanner-v4/pull/149)

- **R4d đạt ca 1**. Dừng ngay trước `sync` rồi mở lại bằng tiến trình khác trên main. Đỉnh 101,071295 USDT, sụt 1,8185%, chặn ở ngưỡng thử 1%. Đối chứng chạy liền mạch cho cùng kết quả. Đã thử cả dừng hai lần, mất khóa ghi, dấu của tài khoản khác và xóa dấu sau khi khôi phục.
- **Giao diện sổ giữ nguyên**. `trade_outcomes` trả `adjusted` khi thời điểm biết dòng tiền muộn hơn thời điểm biết SETTLE. Cờ này không đảm bảo tổng tiền đã thay đổi. Khi tính quyết định dùng `as_of_ms=t, known_by_ms=t`. Khi báo cáo sau đối soát, chỉ dùng dữ liệu đã nạp đến mốc báo cáo. Không ghi đè nhãn R lúc đóng.
- **Ca 2 gốc đạt trên #148**. Tài khoản khớp, lệnh không bị báo lệch giả. Giữ +0,087492619 USDT lúc đóng và −0,023707520 USDT sau đối soát. Thay số lúc đóng 0,01 USDT vẫn bị phát hiện.

## Ba việc cần sửa trong #148

| Ca | Mong đợi | Kết quả ở `ffe9db3` |
|---|---|---|
| Funding đến cuối luồng hoặc chỉ có thêm báo giá | BTC còn 1,5414152 USDT lãi ở cả hai nhánh | Vẫn 1,6299922 USDT. Thêm một lệnh khớp ở ETH mới cho đúng khi đồng hồ nhập ở giờ 10 |
| Phát lại đúng luồng có ETH, đổi đồng hồ nhập từ giờ 10 sang 40 | Số đã quyết toán và thống kê ngày không đổi | Trở lại 1,6299922 USDT |
| Tăng riêng `settled_net_pnl_usdt` trong báo cáo thêm 0,01 USDT | Chặn đối soát lệnh sai dù tổng tài khoản đúng | `reconcile_branch` vẫn trả `ok=True` |

BTC vào giây 1, đóng giờ 4. Nhận kỳ giờ 2 và giờ 10 lúc 10. Kỳ sau khi thoát chỉ chứng minh độ phủ. Thu đúng một lần 0,877 × 101 × 0,001 = 0,088577 USDT. Lệnh ETH làm đối chứng, còn mở nên không cộng vào lợi nhuận đã đóng.

1. Trong `economic_portfolio._feed_context`, dùng [#152](https://github.com/hhhhlalal/crypto-scanner-v4/pull/152) sau khi tích hợp. Truyền nguồn và `replay_received_ms=event["received_ms"]` vào `store.append_funding_rates`. Mỗi lô có cùng mốc nhận. Giữ giờ máy cho luồng nhập bình thường.
2. Trong `_run`, đối soát khi có đủ bằng chứng funding trước khi chụp trạng thái, kể cả lúc không có khớp. Kiểm tra lặp, thiếu mark và nguồn xung đột. Không dùng một lệnh khác để kích hoạt. Kiểm tra cả hai nhánh, khối ngày và tổng so sánh.
3. Trong `opportunity_accounting.reconcile_branch`, nếu báo cáo có cột tiền sau điều chỉnh, so với phép tính độc lập. Từ chối giá trị không hữu hạn và sai quá 0,000001 USDT. Giữ đối chứng hợp lệ cho dữ liệu cũ chưa có cột bổ sung.

## Cách kiểm chứng

Trong worktree của bản cần duyệt, lấy hai tệp kiểm tra từ [#150](https://github.com/hhhhlalal/crypto-scanner-v4/pull/150) nếu chưa có trên main. Chạy tại gốc repo.

```bash
python -m pytest -q tests/test_a2_money_controls.py tests/test_r2a*.py tests/test_r2b*.py tests/test_p12a*.py tests/test_p9_portfolio_replay.py tests/test_p06d*.py
python -m tests.a2_money_audit
```

Lệnh thứ hai trả JSON và mã 1 nếu còn sai lệch. Nhiều phép so sánh có thể phản ánh cùng một lỗi. Không dùng kết quả pytest thay cho lệnh này.

| Bản thử | Kiểm thử pytest đạt | Giá trị sai trên 65 phép đối chiếu |
|---|---:|---:|
| Main `b5bcae6` với hai tệp kiểm tra | 64/64 | 49 |
| #148 `ffe9db3` với hai tệp kiểm tra | 72/72 | 36, gồm 31 R2a và 5 R6 |
| Ghép thử #148 với #152 và nối tạm hai điểm nhập, đồng bộ | 63/63 trên nhóm riêng | 6, gồm 1 R2a và 5 R6 |

Bản ghép thử gọi `sync(observe_at_ms=clock)` ngay sau khi nhập funding. Chỉ thử cục bộ, chưa sửa nhánh của Agent 1. Nhóm 63 gồm `test_a2_funding_receipt`, `test_a2_money_controls`, `test_r2a*`, `test_p9_portfolio_replay` và `test_p12a*`. Không bỏ qua bài nào. R2a được duyệt lại khi không còn mục sai thuộc R2a. R6 có PR riêng.

## Bàn giao R6 và R9

- **R6**. Dùng từng lượng thực nhả trong `released_margin_usdt` của RELEASE, tránh lấy lại toàn bộ `margin_usdt` lúc đóng. Lệnh vào giây 1 giữ 2,2 USDT. Bật nhả nửa vốn ở giờ 4 thì giờ 5 là 9,899389 và giờ 20 là 26,399389 USDT·giờ. Tắt nhả thì lần lượt là 10,999389 và 43,999389. Dù vị thế đã đóng, truy vấn lại giờ 5 phải cắt ở giờ 5. Nếu thay giao diện, báo Agent 2 để cập nhật cách gọi kiểm thử, giữ số đối chứng.
- **R9**. [#151](https://github.com/hhhhlalal/crypto-scanner-v4/pull/151) có `learning.replay_inputs.rule_at` và lệnh kiểm tra mẫu. Quy tắc chỉ có bước lượng 0,01, giá 100, vốn 2 USDT đang được `basket_leg_check` trên main chấp nhận. Agent 1 cần chặn thiếu dữ liệu ở đầu vào tính vốn, giữ đủ rổ. Mẫu đủ 20 mã cần tối thiểu 100 USDT danh nghĩa theo giả thiết của bài kiểm tra. Mẫu không chứng minh khả năng giao dịch thực tế.
- Chưa mở R3. Chưa dùng các kết quả trên để quyết định cấp vốn hay đổi mô hình.

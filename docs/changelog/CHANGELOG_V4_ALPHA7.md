# Changelog v4.0.0-alpha.7 — Entry Policy Lab

## Mục tiêu

Mốc này tìm nguyên nhân tỷ lệ khớp entry thấp mà không nới điều kiện live theo
cảm tính. Hệ thống vẫn là **PAPER / READ-ONLY** và không có code đặt lệnh thật.

## 1. Chẩn đoán ba tầng entry

`entry-policy-lab` đọc outcome paper terminal của đúng `STRATEGY_VERSION` và
`PLAN_POLICY_VERSION`, sau đó báo riêng:

- `NO_FILL_EXPIRED`: giá không chạm vùng entry;
- `NO_CONFIRMATION_EXPIRED`: giá chạm vùng nhưng nến đóng chưa xác nhận;
- filled: entry đã xác nhận, tiếp tục đo TP/SL và net-R sau phí/funding.

Nhờ vậy bot không còn gộp mọi setup không khớp thành một nhóm và sửa sai bộ
phận. Nếu phần lớn là no-touch, vấn đề nằm ở vùng/expiry. Nếu phần lớn là
no-confirmation, lab mới kiểm định điều kiện xác nhận.

## 2. Candidate cố định, không grid-search

- `patient_midpoint`: giữ xác nhận midpoint hiện tại nhưng chờ lâu hơn;
- `directional_zone`: vẫn bắt buộc nến đóng đúng hướng và nằm trong vùng,
  nhưng không bắt buộc reclaim/reject qua midpoint;
- `touch_only_upper_bound`: chỉ đo trần fill-rate, không bao giờ đủ điều kiện
  được chọn vì OHLCV không biết thứ tự tick trong nến.

Policy live không có `entry_confirmation_mode`, nên simulator mặc định
`directional_midpoint` và giữ nguyên kết quả cũ. Mode không hợp lệ fail closed
thành `INVALID_PLAN`.

## 3. Chống leakage và overfit

- Nguồn replay là snapshot paper cùng OHLCV point-in-time đã lưu trong SQLite.
- Chia thời gian 70/30; purge gap bằng tracking horizon lớn nhất.
- Chỉ chọn candidate trên research. Chỉ đúng candidate được chọn mới được mở
  holdout.
- Mặc định chưa replay candidate trước 300 outcome terminal và 30 ngày quan sát.
- Yêu cầu coverage nến tối thiểu 95% ở research và holdout.

Mục tiêu chọn là `average_net_r_per_setup`: lệnh không fill nhận 0R. Gate
holdout đồng thời kiểm tra fill-rate, utility-R, expectancy sau fill, profit
factor và drawdown. Do đó tăng số fill nhưng làm chất lượng kinh tế giảm sẽ bị
từ chối.

## 4. Vận hành

```powershell
python learning_cli.py --version
python learning_cli.py entry-policy-lab
python learning_cli.py entry-policy-lab --latest
python -m unittest discover -s tests -v
```

Daily maintenance tự chạy lab và Training App hiển thị no-touch,
no-confirmation, candidate cùng delta fill/utility. Báo cáo có invariant
`advisory_only=true`, `auto_applied=false`; không đổi Entry/TP/SL, ranking hay
vốn paper.

## 5. Hotfix thông báo và chẩn đoán entry

- Thêm `NTFY_ENABLED=false` theo cơ chế opt-in. Khi tắt, bot không POST và
  không retry HTTP 429; scanner, paper tracker và Training App vẫn chạy.
- File `.env` cũ chỉ có `NTFY_TOPIC` nhưng chưa có công tắc mới cũng mặc định
  không gửi, tránh tự phát sinh một loạt request sau khi nâng cấp.
- Entry Lab nay xét `confirmation_rate_after_touch` thay vì che mất lỗi xác
  nhận khi `no_touch` đồng thời cao. Dashboard hiện tối đa hai chẩn đoán để
  phản ánh cả vùng entry lẫn confirmation gate.

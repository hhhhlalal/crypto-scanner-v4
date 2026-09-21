# Changelog v4.0.0-alpha.8 — Progressive Entry Learning

## Mục tiêu

Cho Entry Policy Lab bắt đầu học sớm hơn mà không đánh đổi tính trung thực của
forward validation. Cổng 300 outcome terminal và 30 ngày vẫn là điều kiện cho
kết luận OOS; alpha.8 bổ sung một tầng tạo giả thuyết trước cổng đó.

## Thay đổi chính

- Tự chạy `research_preview` từ 120 outcome terminal và 2 ngày quan sát.
- Chia dữ liệu theo thời gian và giữ nguyên purge gap bằng tracking horizon.
- Chỉ nạp/replay nến thuộc research; holdout mới hơn bị khóa và không được đọc.
- So sánh bộ candidate cố định theo net-R sau phí/funding trên mỗi setup.
- Chỉ công bố `preview_leader` khi research đủ terminal outcome, đủ fill và
  bar coverage tối thiểu 95%.
- Thêm tiến độ còn thiếu đến cổng OOS đầy đủ trong
  `full_validation_progress`.
- Training App phân biệt rõ `SHADOW PREVIEW` với `CANDIDATE ĐẠT OOS`, đồng
  thời đổi nhãn metric giữa research và holdout theo đúng nguồn bằng chứng.
- Daily learning job tự nhận cơ chế mới vì tiếp tục gọi Entry Policy Lab hiện
  có; không cần scheduler thứ hai.

## Rào chắn an toàn

- `advisory_only=true` và `auto_applied=false` ở cả preview lẫn full lab.
- Preview không đổi entry, TP/SL, ranking, bộ lọc setup hay vốn paper.
- `touch_only_upper_bound` chỉ phục vụ chẩn đoán và không đủ điều kiện được
  chọn.
- Không dùng kết quả holdout để chọn candidate trong preview.

## Cách kiểm tra

```powershell
python learning_cli.py --version
python learning_cli.py entry-policy-lab
python learning_cli.py entry-policy-lab --latest
python -m unittest discover -s tests -v
```

Khi đủ ngưỡng preview nhưng chưa đủ cổng cuối, kết quả phải có:

```text
status: research_preview
evidence_scope: research_only_holdout_locked
auto_applied: false
split.holdout_locked: true
```

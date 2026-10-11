# P6 / Alpha.30 — Tự cải thiện có bằng chứng

P6 mở rộng cơ chế ModelGovernance/ForwardTrial hiện có; không tạo một engine vốn mới.

## Đã triển khai

- Guard calibration trên cohort **prospective**: Brier, log loss, ECE và reliability bins
  cho từng regime đã chụp lúc signal. Fill tính trên mọi setup; profit chỉ tính trên fill.
- Mặc định mỗi regime cần 40 mẫu, 20 fills, 10 signal times, cả hai lớp nhãn; coverage
  regime biết được ≥90%. Candidate ECE ≤0.20, ECE không kém control quá 0.03 và Brier
  không kém quá 0.01. Regime thiếu mẫu không được coi như đã đạt.
- Guard là điều kiện bổ sung, không thay historical gate, paired prospective comparison,
  artifact hashes, data health hoặc model identity. Tổng thể tốt nhưng regime không đạt
  sẽ có `calibration_blocked`. ModelGovernance kiểm tra guard lần nữa trước publication.
- Guard config nằm trong frozen trial bundle. Trial version v2 và engine fingerprint bao
  gồm mã guard. Trial cũ phải giữ audit và đăng ký cặp mới; không sửa fingerprint tại chỗ.
- Calibration hiện được **kiểm định theo regime**; hệ số Platt vẫn được fit trên calibration
  split độc lập của trainer hiện có. Không fit lại xác suất trên forward/holdout, không biến
  confidence chưa kiểm chứng thành lý do tăng leverage/risk. Chưa triển khai calibrator
  riêng từng regime vào inference khi dữ liệu từng nhóm chưa đủ.
- `AdaptiveCycle`: tối đa một lần fit challenger mỗi ngày UTC, `train(promote=False)`, chỉ
  khi data health đạt. Watermark không đổi thì không fit lại cùng dữ liệu. Tôn trọng
  auto-train disabled và manual stop. Claim daily durable ngăn chạy trùng; crash để lại
  trạng thái interrupted, không tự reset evidence hay tạo candidate hàng loạt.
- Trial/monitor đang mở được tiếp tục đánh giá thay vì tạo thêm candidate. Chỉ governance
  mới được thay active shadow bundle; monitor dùng cohort tương lai mới và rollback cũ.
  Sau promotion/rollback, maintenance reload shadow predictor như đường hiện hành.

## Sử dụng

Mặc định tắt coordinator tự đăng ký challenger. Để dùng trên máy chạy paper đã có
incumbent hợp lệ, bật trong `.env` rồi khởi động lại worker:

```dotenv
ADAPTIVE_GOVERNANCE_ENABLED=true
ECONOMIC_AUTO_TRAIN=true
```

```powershell
python learning_cli.py adaptive-status
python learning_cli.py adaptive-cycle
python learning_cli.py model-governance-status
python learning_cli.py model-governance-check
python learning_cli.py model-governance-stop --reason "operator pause"
python learning_cli.py model-governance-rollback --reason "operator review"
```

Chu kỳ đã được nối vào daily learning maintenance, chạy ngoài quote matching. Nếu chưa
có incumbent/artifact/candidate đủ mẫu, báo blocked/no_candidate và giữ nguyên model.
Không cấp API giao dịch hoặc gọi lệnh sàn. CLI status không train/evaluate gate, nhưng
constructor có thể khởi tạo bảng còn thiếu như các status hiện có.

## Chưa làm / giới hạn

Chưa chạy ngày thực trên database của người dùng, chưa có bằng chứng model mới tốt hơn.
Guard ECE dùng 5 bins cố định và threshold vận hành bảo thủ, không phải kiểm định độc lập
chứng minh lợi nhuận. Phần thống kê paired/block trong ForwardTrial vẫn chịu trách nhiệm
về ý nghĩa bằng chứng. Regime hiếm có thể chặn promotion lâu; cần thu dữ liệu, không tự
nới gate. Nhịp hằng ngày không có nghĩa model chắc chắn tốt hơn mỗi ngày.

Coordinator áp dụng economic shadow model hiện hành; P5 vẫn là nghiên cứu bộ lọc scalp,
chưa tự gắn winner của P5 thành policy giao dịch. Gate, stop/rollback và ledger vốn giữ
nguyên. Kết quả tests và CI nằm trên PR P5–P7.

# Alpha.14 — Conditional payoff, shadow only

Alpha.13 ghi lại dự báo trước khi biết outcome. Alpha.14 cải thiện cách tạo
dự báo lợi nhuận đó: hai setup cùng xác suất thắng có thể có mức lời và mức
lỗ khác nhau. Không còn bắt buộc dùng một cặp mức lời/lỗ trung bình cho tất
cả setup khi đã đủ dữ liệu để fit conditional payoff.

## Phạm vi

- Hai hồi quy ridge nhỏ trên 13 feature signal-time có sẵn: dự báo net-R khi
  thắng và net-R khi không thắng, đều điều kiện trên việc đã fill.
- Chuẩn hóa, giới hạn target train theo quantile 1%/99%, regularization và
  shrinkage về prior nhằm giảm độ nhạy khi dữ liệu còn ít. Outcome/PnL đã lưu
  và nhãn dùng để đánh giá luôn giữ nguyên, kể cả thua lỗ đuôi lớn.
- Kết hợp: `EV = P(fill) * [P(lãi|fill) * win_R(x) + (1-P(lãi|fill)) * loss_R(x)]`.
  No-fill có utility bằng 0, không đưa vào hai payoff head.
- Khoảng dự báo của **kết quả từng setup**, mặc định mức bao phủ mục tiêu 80%.
  Đây không phải khoảng tin cậy cho EV và không bảo đảm xác suất ngoài đời.
- So sánh EV mới với baseline trung bình cũ trên cùng xác suất, cùng outcome,
  cùng cửa sổ paper. Dự báo trước outcome tiếp tục được chụp vào ledger Alpha.13.

Toàn bộ vẫn shadow. Không đổi entry/exit, lọc/rerank setup, vốn, vị thế đang
mở hoặc gửi lệnh thật. Không tăng API/indicator trong vòng scan. Inference
payoff chỉ thêm hai phép nhân vector nhỏ; huấn luyện nằm trong job offline.
Alpha.15 (drift/adaptation) chưa nằm trong phiên bản này.

## Tách cửa sổ và nguồn bằng chứng

Dataset chia theo signal-time 70% train / 15% calibration / 15% test như trước.
Purge dùng thời điểm **nhãn có thể biết được sau khi nến đóng**, thay vì chỉ
dùng thời điểm mở nến exit. Trong vùng calibration, 60% mốc đầu hiệu chỉnh
xác suất; 40% mốc sau dành riêng cho sai số payoff, có purge ở ranh giới.

Hai payoff head chỉ fit trên train. Probability calibration không được thấy
nhãn của cửa sổ sai số. Khoảng dự báo lấy quantile hữu hạn của absolute
residual trên ít nhất 30 outcome **paper tracker với net-R đã lưu** trong cửa
sổ sai số. Không dùng proxy hoặc net-R paper legacy tính lại để đủ ngưỡng.
Test cuối chỉ dùng chấm/gate, không chọn hệ số hay độ rộng khoảng.

Khoảng sai số đối xứng quanh EV và có thể rộng, đi qua cả miền lãi và miền
lỗ. Dữ liệu thị trường phụ thuộc thời gian, có selection bias và có thể đổi
phân phối; mức 80% là mục tiêu kiểm định thực nghiệm, không phải bảo đảm phủ
80% dưới drift. Báo cáo có tỷ lệ phủ thật, độ rộng và số mẫu.

## Tương thích và fallback

Model Alpha.13 không có metadata payoff vẫn nạp được, mode `legacy_global`.
Không tự dựng lại payoff hay khoảng sai số cho dự báo cũ. Model mới lưu cả
hai payoff head và fingerprint trong metadata của cặp fill/profit; hai file
không cùng payoff hoặc metadata hỏng sẽ không được ghép thành một model.

Mặc định cần 40 mẫu thắng và 40 mẫu không thắng đã fill trong train. Thiếu
một nhóm thì mode `constant_fallback`: dùng mức trung bình train như trước,
có reason rõ ràng. Tắt `ECONOMIC_PAYOFF_ENABLED` chỉ ảnh hưởng lần train kế
tiếp; không sửa model đã nạp hoặc viết lại snapshot.

Schema feature xác suất và target label không đổi. Không cần xóa model cũ,
xóa SQLite hoặc reset lịch sử. Snapshot ledger mới có thêm trường payoff;
snapshot Alpha.13 vẫn đọc được, thiếu khoảng dự báo được báo là thiếu.

## Gate của conditional candidate

Giữ nguyên gate paper Alpha.13: đủ số mẫu/ngày, hai lớp, AUC/Brier, số setup
được chọn giả định, coverage, utility và profit factor. Bổ sung:

1. Có hiệu chỉnh khoảng sai số bằng paper riêng.
2. Tỷ lệ phủ trên holdout paper đạt tối thiểu `level - tolerance` (mặc định
   `0.80 - 0.15 = 0.65`). Đây là sàn chặn thiếu phủ rõ rệt, không phải kết
   luận đã đạt mức 80%; luôn xem coverage thực tế.
3. MAE EV mới không lớn hơn baseline trung bình cũ trên cùng paper holdout.
4. Utility trung bình của nhóm được chọn giả định không kém baseline khi
   baseline có setup được chọn. Các ngưỡng coverage và số mẫu cũ vẫn áp dụng.

So sánh incumbent tiếp tục dùng cùng cohort OOS. `--force` không vượt các
gate. Candidate không đạt được lưu để xem, không thay model active. Không có
việc tự thử hàng loạt siêu tham số tới khi holdout đẹp.

## Chạy thử trên Windows

Sau khi merge PR, cập nhật source và khởi động lại scanner:

```powershell
git pull --ff-only
python learning_cli.py --version
python learning_cli.py economic-status
python learning_cli.py train-economic --candidate-only
python learning_cli.py backtest-economic
python learning_cli.py feedback-update
python learning_cli.py economic-forward-report
```

Version phải là `4.0.0-alpha.14-conditional-payoff`. Giữ `python main.py` chạy
để thu thập setup mới. Không chép đè `.env` chứa cấu hình riêng; biến mới có
giá trị mặc định và được liệt kê trong `.env.example`.

`train-economic --candidate-only` trả kết quả candidate và lưu artifact; nó
không thay active pair. `backtest-economic` chấm **active shadow**, nên nếu
active còn cũ thì vẫn thấy `legacy_global`. Daily job hoặc `train-economic`
chỉ thay model shadow khi vượt gate. Thiếu dữ liệu sẽ skip hoặc fallback.

Trong `economic-status`, xem `payoff.active_mode`, `reason`, `interval`.
Trong kết quả train/backtest, xem
`by_source.paper_tracker.metrics.payoff` và `global_payoff_baseline`.
Trong `economic-forward-report`, xem
`sources.paper_forward.models.<run_id>.payoff`: MAE mới/cũ, số khoảng dự báo,
coverage và độ rộng. Đây là số liệu từ dự báo thực sự được ghi trước kết quả,
chỉ chấm cohort đã hết horizon theo quy tắc Alpha.13.

Dashboard bổ sung hai ô payoff vào khối feedback và hiển thị mode model
active. `--` / chưa đủ dữ liệu được giữ nguyên ý nghĩa; không biến thành 0
hoặc tự tạo kết quả forward từ replay. Các mẫu rejected giữ nguồn riêng.

Sau chạy thử, gửi `economic-status`, kết quả train candidate và
`economic-forward-report` để xác nhận trước khi bắt đầu Alpha.15. Không cần
ép model đạt gate chỉ để xác nhận phần mềm chạy ổn.

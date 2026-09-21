# Alpha.13 — Fast feedback and prospective economic evaluation

Alpha.13 rút ngắn đường đi từ quan sát tới thống kê học tập và kiểm tra model
trên bằng chứng paper riêng. Không thay tín hiệu, thứ tự setup, vốn paper,
policy đang chạy hoặc đặt lệnh thật. Alpha.14 chưa được triển khai.

## Nâng cấp và kiểm tra

Sau khi merge PR, cập nhật source, giữ `.env` và SQLite hiện có, rồi khởi động
lại scanner. Không cần xóa DB hoặc chạy lại bootstrap. Migration thêm bảng
feedback, có thể chạy lại; outcome paper cũ được giữ nguyên.

```powershell
git pull --ff-only
python learning_cli.py --version
python main.py
```

Ở terminal khác, dùng cùng thư mục và `LEARNING_DB_PATH`:

```powershell
python learning_cli.py feedback-update
python learning_cli.py feedback-status
python learning_cli.py economic-forward-report
python training_app.py
```

- `feedback-update`: resolve một batch từ outcome paper/nến đã có trong DB,
  cập nhật thống kê tăng dần và báo cáo. Không gọi sàn, không cập nhật paper
  tracker thay scanner và không backfill dự báo.
- `feedback-status`: chỉ đọc báo cáo cache, xem `generated_at_ms` để biết tuổi.
- `economic-forward-report`: chấm snapshot/nhãn đã lưu, không chạy resolver.
- Daily job tự cập nhật báo cáo. Dashboard chỉ đọc cache; worker chạy sau mỗi
  vòng paper tracker trong scanner. Nhãn sớm vì vậy vẫn phụ thuộc chu kỳ quét,
  độ trễ dữ liệu và ngân sách worker, không phải phản hồi tức thì.

## Ledger và thời điểm biết nhãn

Mỗi setup paper **mới đăng ký** được chụp trước khi tracker xét outcome.
Snapshot giữ feature, plan/policy, regime, xác suất fill/profit, expected net-R,
thời điểm dự báo, thời điểm train, schema và run ID của model. Snapshot và
nhãn có trigger cấm sửa/xóa; khóa duy nhất chống ghi lặp. Con trỏ tiêu thụ
nhãn và thống kê được commit cùng transaction để chạy lại không học lặp.

Chỉ chụp trong nến đầu tiên sau signal. Setup cũ, setup đã fill/đóng, hoặc
không ghi được snapshot trước outcome sẽ không được dựng lại thành forward
evidence. Thiếu model/provenance vẫn ghi setup và nhãn nhưng không chấm xác
suất. Dự báo có thời điểm tương lai hoặc cũ hơn signal cũng bị loại khỏi chấm.

| Nhãn | Khi có thể ghi | Nguồn giá trị |
|---|---|---|
| Fill = 1 | Nến confirmation đã đóng | Fill-time của tracker / replay riêng |
| Fill = 0 | Cửa sổ entry kết thúc, không khớp | Expiry đã quan sát |
| Profit given fill | Lệnh đã đóng và nến exit đã đóng | Dấu của net-R |
| Utility | Kết quả terminal đã biết | Net-R paper đã lưu; no-fill = 0 |

Lệnh OPEN không có nhãn lỗ; exit bar đang mở không có nhãn terminal. Dữ liệu
thiếu được giữ pending, quá grace period thì quarantine. Nhãn mâu thuẫn bị
quarantine, không sửa nhãn cũ. Báo cáo không biến thiếu kết quả thành 0.

Thống kê tăng dần gồm số mẫu, trung bình outcome, sai số dự báo và posterior
Beta(1,1) cho tỷ lệ fill/profit, chia theo source/model/regime/policy. Đây là
**diagnostic learner**, chưa cập nhật trọng số ML online. Nhãn đến sớm có
thiên lệch theo độ trễ; thống kê lifetime là tạm thời, có thể chứa quan sát
trước khi phát hiện mâu thuẫn. Không dùng các tỷ lệ này để đổi model/vốn.

## Setup bị loại và giới hạn tải

Chỉ lấy ứng viên đã qua shortlist/depth hiện có nhưng thất bại ở gate cuối
hoặc bị giới hạn số setup. Ghi đúng lý do gate; chọn tối đa 3 mẫu mỗi vòng
bằng hash symbol/signal, tối đa 100 mẫu rejected đang chờ. Đây là mẫu có giới
hạn, không đại diện mọi setup bị loại; không thể ước tính nhân quả hiệu quả
của việc nới gate từ mẫu này. Không tăng API hay tạo vị thế paper cho chúng.

Nguồn `rejected_shadow` replay OHLCV theo plan/policy/cost snapshot đã cố định.
Chỉ dùng chuỗi nến đóng liên tục; tối đa 512 nến mỗi setup. Kết quả là
counterfactual theo mô hình OHLCV, không phải khớp lệnh thật hoặc bản execution
stress của Alpha.11. Nguồn `paper_forward` lấy net-R đã lưu từ tracker.

Mặc định capture tối đa 50 setup/vòng, resolve tối đa 100, trong đó tối đa
20 rejected; có phần ngân sách riêng cho mỗi nguồn. Poll tối thiểu 60 giây,
consume tối đa 500 nhãn, báo cáo tối đa 2.000 snapshot gần nhất **mỗi nguồn**.
Ngân sách 1,5 giây được kiểm tra giữa các đơn vị công việc có giới hạn, không
phải hard timeout; SQLite có thể chờ lock theo timeout 30 giây sẵn có.
`FEEDBACK_ENABLED=false` dừng capture/worker, giữ ledger để đọc báo cáo.

## Đọc kết quả đúng cách

`sources.paper_forward.models.<run_id>` chấm dự báo đã ghi trước outcome.
Chỉ cohort đã hết **toàn bộ horizon** được chấm chính thức, kể cả lệnh đóng
sớm. Snapshot chưa có nhãn terminal vẫn nằm trong mẫu số coverage; nhờ vậy
không chỉ chấm những lệnh thắng/fill nhanh. Xem `terminal_coverage`,
`forecast_coverage`, Brier/reliability bins và utility net-R theo từng model.
Profit metrics chỉ dùng các lệnh đã fill; no-fill vẫn nằm trong utility/setup.

Mặc định ít hơn 30 dự báo có nhãn hoặc coverage chưa đầy đủ được ghi
`insufficient_or_incomplete_evidence`; đủ ngưỡng vẫn chỉ `descriptive_only`.
Số coin/ngày/signal-time là độ đa dạng, không phải số thử nghiệm độc lập.
Không gộp model hoặc gộp rejected vào paper. Đây vẫn là lợi nhuận mô phỏng,
chưa chứng minh bot kiếm tiền thật.

## Cổng thay model economic shadow

Train/calibration vẫn có thể dùng dữ liệu proxy làm prior. Nhưng thay model
economic shadow phải vượt holdout theo thời gian **chỉ gồm paper tracker**:
mặc định 60 terminal, 20 filled, ít nhất 7 ngày, đủ hai lớp của cả hai head,
và toàn bộ gate AUC/Brier/coverage/utility/PF hiện có. `--force` chỉ tác động
điều kiện train, không vượt qua cổng này. Net-R paper đã lưu được giữ nguyên;
paper legacy chỉ có gross-R/tính lại phí không được tính vào cổng.

Incumbent phải tương thích strategy/policy/schema và có cùng holdout OOS để
so sánh; thiếu bằng chứng thì giữ candidate. Điểm mixed-source vẫn có trong
diagnostics nhưng không quyết định promotion. `backtest-economic` là replay
trên holdout, khác với `economic-forward-report` chấm dự báo đã chụp. Trường
legacy `forward_validation` được đánh dấu không có đủ capture provenance.

Model candidate có thể chưa có dự báo prospective; vì vậy cổng trên dùng
paper holdout replay để cho phép chạy shadow, không gọi replay là forward
evidence. Alpha.13 không biến thống kê phản hồi sớm thành cổng promotion.

## Kết quả cần xác nhận trước phiên bản tiếp theo

Kiểm tra version đúng Alpha.13, scanner không báo lỗi feedback, setup mới
xuất hiện ở `window_predictions`, nhãn fill tăng khi có confirmation và
utility chỉ xuất hiện sau đóng lệnh. Ban đầu `no_data`, thiếu model hoặc
coverage thấp là bình thường. Gửi kết quả `feedback-status` và
`economic-forward-report` sau khi đã có một số setup hết horizon để review.
Không tự chuyển sang Alpha.14 trước khi người dùng xác nhận.

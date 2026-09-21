# Alpha.17 — Đánh giá hiệu quả học

Alpha.16 bổ sung các nhãn mô phỏng có kiểm soát vào phần train xác suất.
Alpha.17 kiểm tra lợi ích của phần bổ sung này bằng một model đối chứng
được huấn luyện cùng lần, rồi thêm điều kiện cải thiện trước khi cho model
có augmentation thay model shadow.

## Phép so sánh

- Candidate nhận train gốc và proxy hợp lệ Alpha.16. Control chỉ nhận train
  gốc. Hai bên dùng cùng hàm fit, tham số cố định/seed, feature order, trọng số gốc,
  split và cửa sổ calibration. Không search hyperparameter hoặc chọn nhiều
  control để lấy kết quả đẹp nhất.
  Hệ số cân bằng lớp vẫn được hàm fit hiện có tính từ dữ liệu của mỗi bên;
  đây cũng là một phần tác động của việc bổ sung mẫu.
- Payoff heads và payoff trung bình đều fit từ train gốc như Alpha.14.
  Mỗi bên tự fit Platt calibration và khoảng dự báo từ cùng các cửa sổ
  calibration đã dành riêng. Không dùng holdout để fit, chỉnh ngưỡng hay
  quyết định thêm/bớt proxy.
- Cùng một nhóm `paper_tracker` với utility provenance
  `paper_tracker_observation` dùng để chấm cả hai bên. Historical replay
  và rejected shadow không được cộng vào bằng chứng so sánh này.
- Nhóm paper cần tối thiểu ngưỡng holdout economic hiện có: 60 terminal,
  20 filled, 7 ngày signal span; thêm ít nhất 20 signal-time, đủ hai lớp fill
  và profit. Nhãn phải hữu hạn, nhất quán với utility, xảy ra sau signal và
  khả dụng trước thời điểm model được fit xong. Một dòng paper sai provenance,
  trùng identity hoặc không hợp lệ trong cửa sổ chấm sẽ chặn so sánh.
- Xét tối đa 5.000 dòng paper mới nhất, không cắt đôi nhóm cùng signal-time.
  Nếu chỉ một nhóm mới nhất đã vượt ngân sách, giữ trạng thái thiếu bằng
  chứng. Không làm đầy nhóm bằng dữ liệu từ nguồn khác.

Đây là **chronological holdout replay trên các setup đã terminal**, không
phải dự báo đối chứng đã ghi trước outcome hay thử nghiệm giao dịch ngẫu
nhiên. Nhóm terminal có thể thiên lệch về thời gian giữ lệnh; hai bên được
so sánh trên cùng nhóm, nhưng không vì thế đại diện cho mọi cơ hội thị trường.

## Cổng cải thiện

Điểm chính là Brier chuẩn hóa cho ba kết quả: không fill, fill và lỗ/hòa vốn,
fill và có lãi. Từ hai head, phân phối là
`[1-P(fill), P(fill)*(1-P(profit|fill)), P(fill)*P(profit|fill)]`.
Brier bằng một nửa tổng bình phương sai số của ba xác suất; càng thấp càng tốt.

Tính sai số trung bình trong từng signal-time, sau đó cho mỗi mốc trọng số
bằng nhau. Như vậy một thời điểm có nhiều coin không tự áp đảo toàn bộ kết quả.
Mức cải thiện bằng Brier control trừ Brier candidate, rồi trừ đệm phân tán
`1.64 * std(chênh lệch theo mốc) / sqrt(số mốc)`; phần còn lại phải đạt 0.002.
Đệm này là quy tắc vận hành, **không phải khoảng tin cậy thống kê**: các mốc
có thể tương quan theo thời gian và các lần train có thể dùng lại holdout.

Các điều kiện bổ sung, cũng lấy trung bình cân bằng theo signal-time:

| Kiểm tra | Mức suy giảm tối đa của candidate so với control |
| --- | --- |
| Brier fill | +0.005 |
| Brier profit trên filled | +0.005 |
| MAE expected net-R | +0.02R |
| Utility trên mỗi cơ hội | -0.02R |

Utility trên mỗi cơ hội dùng ngưỡng fill/profit/expected-R hiện có; setup
không được model chọn nhận 0R trong mẫu số chung. Không chỉ so trung bình
những lệnh được chọn, vì hai bên có thể chọn số lượng khác nhau. Đây là
utility mô phỏng với risk bằng nhau, chưa tính phối hợp vốn/tương quan danh mục.

Nếu thiếu dữ liệu, hết ngân sách, lỗi control hoặc không vượt so sánh,
model có augmentation giữ ở candidate. Các gate paper, AUC/Brier, coverage,
utility, incumbent, payoff và live-mode trước đó vẫn phải pass. `--force`
không bỏ qua cổng hiệu quả học; `--candidate-only` luôn giữ model active.
Control chỉ là artifact kiểm định, không tự thay model nào.

## Chi phí và audit

- Không train đối chứng khi không có proxy bổ sung hoặc paper chưa đủ điều
  kiện. Tối đa thêm hai head trong mỗi lần economic train đủ điều kiện.
- Ngân sách mặc định 50.000 dòng train gốc + các cửa sổ calibration; giới hạn
  cấu hình tối đa 100.000 dòng. Vượt giới hạn giữ candidate có augmentation.
  Không tăng tần suất daily job hay tạo train trong scan/dashboard.
- Lưu cả candidate và control cùng metadata, hash file model, fingerprint
  train/calibration/holdout, engine, cấu hình và phiên bản runtime. Báo cáo
  đo thời gian fit xác suất của hai bên để thấy chi phí học thêm.
- Bảng `learning_efficacy_runs` có index theo strategy/policy/target và thời
  gian; không cho update/delete. Audit được ghi trước khi copy model active.
  Mỗi run có kết quả riêng; không cộng nhiều run thành bằng chứng độc lập.
- Model Alpha.16/cũ tiếp tục tải được; không cần train ngay khi nâng cấp.
  Cặp sidecar mới phải có cùng audit hiệu quả học. Không sửa lại nhãn/DB cũ.

## Chạy và đọc kết quả

Giữ nguyên DB/model/`.env`, cập nhật source và khởi động lại scanner/Training
App. Version mới là `4.0.0-alpha.17-learning-efficacy`.

```powershell
python learning_cli.py --version
python learning_cli.py learning-efficacy-status
python learning_cli.py learning-efficacy-report
python learning_cli.py economic-status
```

Hai lệnh efficacy chỉ đọc audit. `status` trả run gần nhất; `report` có
`latest` và tối đa 20 `recent_runs`. Chạy lặp không train lại, đổi nhãn,
chấm lại holdout hay tạo thêm bằng chứng. Daily maintenance chạy trainer
như trước; khi đủ dữ liệu có thể thử `train-economic --candidate-only`.

| Trạng thái | Cách đọc |
| --- | --- |
| `not_run` | Chưa có lần train Alpha.17 |
| `not_applicable` | Lần train không dùng nhãn bổ sung, không cần control |
| `insufficient_evidence` | Thiếu/không hợp lệ paper holdout hoặc thiếu đa dạng |
| `comparison_budget_exceeded` | Số dòng cần cho control vượt ngân sách |
| `comparison_error` | Không hoàn tất được fit/chấm control; không qua gate |
| `inconclusive` | Chưa có mức cải thiện vượt đệm và ngưỡng |
| `regressed` | Điểm chính hoặc điều kiện phụ cho thấy suy giảm |
| `improved` | Qua so sánh control; vẫn cần các gate model khác |
| `disabled` | Efficacy và augmentation đã tắt cho lần train này |

Dashboard thêm bảng **Nhãn bổ sung có giúp model học tốt hơn?** với số mẫu,
điểm sai số hai bên, cải thiện sau đệm và thời gian fit thêm. Bảng luôn nói
về lần train gần nhất, không khẳng định hiệu quả của mọi model đang hoạt động.

`LEARNING_EFFICACY_ENABLED=false` tắt control và tắt đưa proxy vào train mới;
vẫn thu mẫu shadow. Hoặc giữ efficacy bật và dùng
`ACTIVE_LEARNING_TRAINING_ENABLED=false` để train theo dữ liệu gốc. Không có
công tắc bỏ qua so sánh mà vẫn tự promote model có augmentation.

Giữ PAPER/SHADOW/READ-ONLY. Không đổi entry/exit, ranking, cấp vốn, vị thế
đang mở hay gửi lệnh sàn. Chạy đúng và `improved` chưa chứng minh kiếm được
tiền thực tế. Alpha.18 chờ người dùng xác nhận kết quả Alpha.17.

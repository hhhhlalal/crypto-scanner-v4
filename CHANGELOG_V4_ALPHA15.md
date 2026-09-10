# Alpha.15 — Drift và học có kiểm soát

Alpha.13 lưu dự báo trước outcome; Alpha.14 học payoff theo setup. Alpha.15
quan sát khi đầu vào hoặc sai số của model hiện tại thay đổi, dùng phản hồi
paper mới để đề nghị huấn luyện lại sớm hơn. Không cập nhật trọng số sau mỗi
lệnh: bộ đếm phản hồi tăng dần, còn model được fit lại trong daily maintenance
với các cửa sổ thời gian và cổng kiểm định hiện có.

## Phạm vi và dữ liệu

- Theo dõi riêng `paper_forward` của **cùng model, strategy, policy, target và
  feature schema**. Model cũ vẫn dùng được; không cần train chỉ để nâng cấp.
- Reference là nhóm dự báo forward đầu tiên hợp lệ, tối đa 120 setup. Đóng
  băng reference sau khi cả nhóm đủ thời gian theo dõi và có nhãn hợp lệ.
  Đổi model hoặc cấu hình monitor tạo phạm vi reference mới.
- Nhóm gần nhất cũng giới hạn 120 dự báo. Chỉ chấm các dự báo đã qua toàn bộ
  horizon; mọi nhãn phải được quan sát, ghi vào ledger trước thời điểm đánh
  giá và mang provenance `paper_tracker_observation`.
- Mỗi nhóm cần ít nhất 60 dự báo hợp lệ, 20 mốc tín hiệu và 3 ngày có tín hiệu.
  So sánh Brier profit cần thêm ít nhất 20 filled ở mỗi nhóm; fill Brier và
  utility MAE vẫn chấm được khi thị trường chỉ tạo no-fill hoặc toàn thua.
  Tất cả dự báo đã trưởng thành
  trong nhóm phải có nhãn hợp lệ; pending/quarantine/forecast thiếu provenance
  vẫn nằm trong mẫu số. Mẫu mới phải bắt đầu sau horizon cuối của reference.
- Không chia đôi nhóm tín hiệu cùng timestamp tại biên giới hạn. Nhóm gần
  nhất quá 72 giờ kể từ horizon cuối sẽ không kích hoạt học sớm.
- Không trộn rejected shadow, historical proxy, model cũ hoặc nhãn sớm vào
  bằng chứng đề nghị refresh. Không tái dự báo quá khứ.

## Điều gì được phát hiện?

1. **Thay đổi đầu vào**: khoảng cách giữa hai phân phối thực nghiệm (KS) của
   10 feature có sẵn ở signal-time: trend, ADX, Bollinger percentile, relative
   volume, setup score, phía giao dịch, RR dự kiến, khoảng cách entry/stop và
   spread. Ngưỡng mặc định 0.25. Trạng thái `input_shift` chỉ báo thay đổi đầu
   vào; tự nó không đủ để yêu cầu train.
2. **Sai số tăng**: MAE của expected net-R tăng ít nhất cả 0.25R và 25% so với
   reference, hoặc Brier của fill/profit tăng ít nhất 0.05. Kết quả thật được
   dùng nguyên vẹn, không cắt các khoản thua lỗ lớn trong báo cáo.
3. **Xác nhận bằng dữ liệu mới**: ít nhất hai lần phát hiện, mỗi lần tiếp theo
   có tối thiểu 30 dự báo mới ở các signal-time sau lần đã tính, trải trên
   ít nhất 20 mốc. Poll lại, restart hoặc sửa nhãn muộn không tự tăng xác nhận.
   Hết suy giảm hoặc gặp dữ liệu thiếu/cũ sẽ xóa chuỗi xác nhận.

Đây là ngưỡng vận hành trên dữ liệu paper tương quan, không phải kiểm định
thống kê về concept drift. Hai cửa sổ gần nhất có thể chồng lấn. Reference
cũng có thể vốn đã dự báo kém; `stable` không đồng nghĩa có lợi nhuận. Thay
đổi danh sách coin, regime, tỷ lệ chọn setup hoặc chất lượng dữ liệu đều có
thể làm metric thay đổi. Báo cáo giữ số mẫu, coverage và cơ cấu regime để đọc
đúng bối cảnh; không khẳng định nguyên nhân chỉ từ một alarm.

## Học sớm nhưng giữ kiểm định

Đường auto-train thông thường vẫn giữ nguyên. Nếu dataset đã đủ điều kiện
train nhưng chưa đủ `ECONOMIC_MIN_NEW_OUTCOMES` (mặc định 100), một alarm đã
xác nhận có thể dùng tối thiểu 30 **nhãn utility paper mới thực sự khả dụng
sau lần train hoặc thử refresh gần nhất** để đề nghị refresh. Nhãn cũ nhập
muộn không tính mới.

- Cooldown tối thiểu 24 giờ, đồng thời tôn trọng cooldown economic nếu dài hơn.
  Tính từ lần train thường gần nhất hoặc lần thử refresh gần nhất, kể cả lỗi.
- Dùng nguyên trainer, không truyền `force=True`, không giảm sample/day/class
  minimum, không nới điều kiện split, purge, calibration hoặc holdout.
- Candidate mới phải vượt paper holdout, AUC/Brier, utility, coverage, incumbent,
  payoff baseline và interval gates Alpha.13–14 mới được thay model **shadow**.
- Metadata model và registry ghi lại model nguồn, evidence ID và attempt ID.
  Claim SQLite chống hai tiến trình dùng cùng bằng chứng. Lần lỗi/skip cũng
  giữ lịch sử và cooldown; cùng evidence không được thử lại tự động. Nếu
  process chết, claim đã ghi vẫn giữ chỗ; sau cooldown cần cửa sổ dữ liệu mới.
- Tắt `DRIFT_AUTO_REFRESH` để chỉ theo dõi; `DRIFT_ENABLED=false` tắt monitor.
  Learning live mode, feedback tắt, economic disabled hoặc auto-train tắt
  đều không được dùng đường refresh. Các cổng promotion không thay đổi.

Giữ PAPER/SHADOW/READ-ONLY. Không đổi entry/exit, rank, vốn, vị thế đang mở,
không gửi lệnh sàn. Không có API mới, indicator mới hay huấn luyện trong vòng
scan. Monitor chạy cùng daily job; dashboard chỉ đọc cache. Query có index
theo model, tối đa hai nhóm N+1 dự báo (mỗi dự báo tối đa ba nhãn); bộ nhớ và
kích thước reference được chặn bởi cấu hình, tối đa 2.000 dự báo mỗi nhóm.

## Nâng cấp và kiểm tra trên Windows

Giữ nguyên DB, model và `.env` hiện có. Cập nhật source, khởi động lại scanner
và Training App để lấy version mới; các bảng/index mới được tạo idempotent.

```powershell
python learning_cli.py --version
python learning_cli.py feedback-update
python learning_cli.py drift-report
python learning_cli.py drift-status
```

`drift-report` chỉ cập nhật chẩn đoán và số xác nhận, không train. Lệnh
`drift-status` chỉ đọc cache. Việc học sớm chạy trong daily maintenance của
`python main.py`; bảng drift trên dashboard cho thấy reference/recent MAE,
feature shift, số xác nhận, nhãn mới, lý do đang chờ và attempt gần nhất.

| Trạng thái | Ý nghĩa |
| --- | --- |
| `no_compatible_active_model` | Chưa có cặp economic model với metadata phù hợp |
| `insufficient_evidence` | Mẫu ít, thiếu nhãn, trùng cửa sổ, thiếu đa dạng hoặc quá cũ |
| `stable` | Chưa thấy sai số tăng vượt ngưỡng |
| `input_shift` | Phân phối đầu vào đổi, chưa đủ bằng chứng sai số tăng |
| `drift_watch` | Sai số tăng, đợi xác nhận bằng dữ liệu mới |
| `drift_confirmed` | Sai số tăng đã xác nhận; xem `adaptation.reason` để biết có được refresh |

Điều kiện bàn giao: version là `4.0.0-alpha.15-drift-adaptation`; dashboard và
hai lệnh drift chạy được với DB hiện tại; gọi báo cáo lặp không tăng số xác
nhận; scanner vẫn ghi paper bình thường. Chưa có đủ cohort thì giữ trạng thái
thiếu bằng chứng, không cần xóa DB hoặc chỉnh ngưỡng xuống để làm báo cáo xanh.

Alpha.16 chưa nằm trong phiên bản này.

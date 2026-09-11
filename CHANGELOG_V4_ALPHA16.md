# Alpha.16 — Active paper learning

Alpha.13 ghi dự báo trước outcome, Alpha.14 học payoff theo setup và Alpha.15
theo dõi suy giảm dự báo. Alpha.16 dùng ngân sách shadow hiện có để quan sát
các setup bị loại có thể bổ sung thông tin cho model, rồi cho phép một phần
nhãn mô phỏng hợp lệ tham gia huấn luyện xác suất có kiểm soát.

## Chọn mẫu trong vòng scan

- Chỉ xét setup `feedback_eligible` đã qua các gate dữ liệu/thanh khoản hiện
  có, có lý do bị loại và trade plan hợp lệ. Không tạo thêm API request,
  indicator hoặc order book fetch. Không đổi setup được chọn giao dịch.
- Ưu tiên ghi `paper_forward` trước. Ngân sách rejected mặc định tối đa 3
  mẫu mỗi batch, tối đa 100 mẫu đang pending; vẫn nằm trong tổng 50 capture.
  SQLite chia sẻ một ngân sách theo exchange, strategy, policy và khoảng
  nến quan sát UTC, kể cả khi restart, đổi cấu hình hoặc chạy hai process.
  Setup cùng symbol/side đang chờ hoặc còn trong horizon không được ghi lại.
- Xét tối đa 200 ứng viên, chọn thứ tự bằng hash symbol và thời điểm tín hiệu
  để tránh phụ thuộc thứ tự vòng lặp. Giữ một slot khám phá bằng hash; các
  slot còn lại ưu tiên độ bất định dự báo và regime ít được quan sát.
- Độ bất định lấy từ Gini của P(fill), P(lãi|fill), với thành phần profit
  nhân P(fill). Dự báo phải có provenance thời gian hợp lệ, đúng target và
  feature schema. Khi chưa có model phù hợp, thành phần bất định bằng 0;
  vẫn có thể chọn bằng hash và độ phủ regime để khởi đầu thu thập dữ liệu.
- Độ phủ chỉ đếm tối đa 500 snapshot đã ghi trước batch hiện tại, cùng
  strategy/policy. Không đọc nhãn hay PnL để chọn mẫu. Regime UNKNOWN không
  nhận bonus độ mới. Điểm ưu tiên là 70% bất định + 30% độ mới, giảm theo số
  mẫu cùng regime/side đã chọn trong batch; mỗi base asset tối đa một slot.
- Mỗi snapshot ghi selector version, cấu hình, batch ID, lane khám phá/ưu
  tiên, điểm, rank và fingerprint pool. Bảng `feedback_selection_batches`
  ghi danh sách prediction thực sự đã capture; không cho update/delete.

Regime/side diversity chỉ là cách giảm tập trung mẫu, chưa phải mô hình
tương quan danh mục. Hash exploration có tính tái lập, không phải nhóm đối
chứng ngẫu nhiên không thiên lệch. Báo cáo giữ từng model, selector/config
và lane riêng; không dùng chênh lệch giữa các nhóm để khẳng định model tốt hơn.

## Nhãn nào được dùng để học?

Nhãn của `rejected_shadow` vẫn được resolver Alpha.13 tạo từ OHLCV đã đóng
với provenance `rejected_ohlcv_counterfactual`. Không ghi nhãn này vào bảng
outcome paper/historical gốc. Chỉ loader riêng cho phần train xác suất được
đọc thêm các prediction đáp ứng tất cả điều kiện:

1. Cùng strategy/policy, đúng target/schema hiện tại, có snapshot Alpha.16
   và thuộc batch audit bất biến đã ghi. Snapshot legacy hoặc hash fallback
   không được tự gắn lại nhãn nguồn để đưa vào augmentation.
2. Trạng thái complete, có fill/utility và profit khi filled. Không dùng
   pending, quarantine, nhãn mâu thuẫn, sai provenance hoặc feature không hữu hạn.
3. Signal nằm trong khoảng train gốc; capture phải trước horizon. Toàn bộ
   horizon, thời điểm nhãn khả dụng **và thời điểm ghi nhãn** phải trước biên
   calibration, đồng thời không ở tương lai tại lúc train. Nhãn nhập muộn
   sau biên cũng bị loại, dù outcome xảy ra trước biên.
4. Không trùng symbol/side/signal-time với frame gốc hoặc proxy đã thêm.

Loader xét tối đa 1.000 prediction gần nhất trong khoảng train (mỗi prediction
tối đa 3 nhãn). Số thêm không vượt 25% số dòng train gốc; trọng số của mỗi
nhãn là 0.25 cho cả fill và profit. Cấu hình chỉ được giảm hai tỷ lệ này;
giới hạn cứng số prediction có thể cấu hình là 5.000. Metadata ghi số xét,
số thêm, lý do loại, khoảng thời gian và fingerprint/danh sách prediction.

Các mẫu thêm chỉ đi vào hai head **P(fill), P(lãi|fill)**. Dữ liệu gốc tiếp
tục quyết định mọi sample/day/class minimum và mốc chia 70/15/15. Không thêm
proxy vào calibration xác suất, calibration khoảng dự báo, holdout, fit
payoff, payoff trung bình, drift hoặc bộ đếm nhãn kích hoạt retrain.

Daily maintenance vẫn dùng lịch học Alpha.15. Model candidate phải vượt
các gate paper holdout, AUC/Brier, utility, coverage, incumbent và payoff
hiện có mới được thay model shadow. Cả cặp model ghi cùng audit augmentation.
Thêm nhiều nhãn có thể giúp học, nhưng cũng có thể tăng thiên lệch từ mô
phỏng; đây chưa phải bằng chứng cải thiện lợi nhuận hay tốc độ học thực tế.

## Nâng cấp và xác nhận kết quả

Giữ nguyên DB/model/`.env`; cập nhật source, khởi động lại scanner và Training
App. Migration tạo bảng/index idempotent, không yêu cầu reset hoặc backfill.

```powershell
python learning_cli.py --version
python learning_cli.py feedback-update
python learning_cli.py active-learning-report
python learning_cli.py active-learning-status
python learning_cli.py economic-status
```

- Version: `4.0.0-alpha.16-active-paper-learning`.
- `active-learning-report` cập nhật thống kê từ ledger; `active-learning-status`
  chỉ đọc cache. Hai lệnh không tạo mẫu hay train. Scanner `python main.py`
  thu mẫu mới và daily job xử lý học như trước.
- Dashboard **Chọn mẫu để học** hiển thị pool, capture/ngân sách, pending và
  số nhãn bổ sung vào lần train gần nhất. Báo cáo JSON có metric theo lane
  trong từng model. Đây là chẩn đoán trên cửa sổ capture giới hạn.
- `no_data`, chưa có lần train mới hoặc `added_samples=0` đều có thể đúng khi
  vừa nâng cấp. Phải đợi tín hiệu mới, đầy đủ horizon, nhãn được ghi kịp và
  dataset gốc đủ điều kiện; không giảm gate để làm số hiển thị tăng.
- Khi đã đủ dữ liệu, có thể kiểm tra thủ công bằng
  `python learning_cli.py train-economic --candidate-only`. Xem
  `active_learning` trong metadata candidate và `economic-status` để xác
  nhận số mẫu, trọng số và lý do loại. Lệnh này giữ model active hiện tại.
- `ACTIVE_LEARNING_TRAINING_ENABLED=false` giữ chọn mẫu nhưng tắt bổ sung
  vào train; `ACTIVE_LEARNING_ENABLED=false` tắt augmentation và dùng chọn
  hash có giới hạn. `FEEDBACK_ENABLED=false` tắt capture/resolution feedback;
  muốn ngừng sử dụng cả nhãn đã thu thì tắt training augmentation riêng.

Tiêu chí bàn giao: lệnh/dashboard chạy với DB đang dùng, mẫu không vượt ngân
sách, gọi capture lặp không mở rộng cùng batch, paper vẫn chạy bình thường.
Giữ PAPER/SHADOW/READ-ONLY: không đổi entry/exit, ranking, vốn hay vị thế đang
mở và không gửi lệnh sàn. Alpha.17 chờ xác nhận sau khi chạy thử Alpha.16.

# Alpha.18 — Phục hồi paper tracker và thử nghiệm dự báo tương lai

Bản này tiếp nối thay đổi của người dùng tại `dab89ae`, giữ hai script chẩn
đoán và nối các cấu hình backfill vào luồng chạy. Version:
`4.0.0-alpha.18-forward-trials-recovery`.

## Sửa lệnh đứng ở DATA_REPAIR_PENDING

Các nguyên nhân tìm thấy trong source:

- Tracker chỉ chép `horizon + 2` nến cuối. Một nến thiếu nằm ngoài đoạn này
  không được bù dù nó vẫn có trong frame scanner vừa lấy.
- Đường chép nến dùng tên symbol chính xác; `COIN/USDT` và
  `COIN/USDT:USDT` có thể không ghép được với nhau.
- Coin rời universe hoặc không qua quality gate dành cho indicator không
  còn được cấp đủ nến cho lệnh active.
- Hai hàm intrabar loại `DATA_REPAIR_PENDING` khỏi watchlist và cập nhật
  giá, khiến cả quan sát giá của lệnh đã khớp cũng có thể ngừng.
- Timeline đang mở chỉ tải một lần. Một snapshot scan cũ còn có thể ghi
  đè mark intrabar mới hơn.

Luồng phục hồi mới:

1. Chép toàn bộ frame đã fetch của symbol active, hỗ trợ alias futures.
   `PAPER_BACKFILL_TAIL_BARS=0` là mặc định; số dương giới hạn tail.
2. Kiểm tra cả lỗ hổng giữa path, cuối path và path chưa có nến nào.
   Tracker chỉ replay phần nến đóng liên tục nằm trong horizon. TP/SL đã
   quan sát trước lỗ hổng vẫn được ghi nhận; entry đã xác nhận được giữ lại.
3. Worker tìm đúng nến thiếu đầu tiên và gọi OHLCV lịch sử bằng `since`.
   Không phụ thuộc danh sách Top-N, không yêu cầu đủ EMA200, không đưa nến
   đang chạy vào DB. Cùng exchange và hợp đồng futures với lệnh cũ.
4. Mặc định tối đa **8 request/chu kỳ**, một page/request, kiểm tra tối đa
   200 lệnh; dùng chung rate limiter của scanner. Lease/retry trong SQLite
   tránh hai worker tải trùng; hàng đợi luân phiên để lệnh mới không bị đói.
5. Sau backfill, tracker tiếp tục replay cùng `paper_trade_id`; portfolio
   và event giữ cách xử lý idempotent hiện có. Giá live/cảnh báo intrabar
   tiếp tục trong lúc sửa dữ liệu, nhưng không xác nhận TP/SL từ tick.
6. Timeline đang mở được làm mới cùng dashboard; response cũ không ghi
   đè timeline khác. Mark scan cũ không ghi đè giá intrabar mới hơn.

`PAPER_REPAIR_REFETCH_BARS=0` dùng `TIMEFRAMES.ohlcv_limit` cho page lịch sử;
tối đa 1.000 nến/request. Đây **không phải tuổi tối đa của nến có thể sửa**.
Nến cũ hơn cửa sổ quét gần nhất vẫn có thể lấy bằng `since`. Khi sàn không
còn trả dữ liệu hoặc request lỗi, hồ sơ giữ trạng thái thiếu dữ liệu, không
tự được gán lãi/lỗ, hoàn vốn hay kết quả 0R. Xem lỗi và lịch retry bằng CLI.

```powershell
python learning_cli.py --version
python learning_cli.py paper-repair-status
python learning_cli.py paper-repair
python learning_cli.py paper-board --watch
```

Scanner tự chạy recovery trước khi cập nhật tracker mỗi vòng. `paper-repair`
chỉ chạy một batch ngay, hữu ích để sửa backlog sau nâng cấp; nó tuân thủ
cùng thời gian retry, không reset hay xóa lệnh. Dashboard chỉ đọc SQLite,
nên cần scanner đang chạy để giá tiếp tục được cập nhật. Timeline ghi sự
kiện giao dịch, không thêm một sự kiện cho mỗi lần giá đổi.

| Cấu hình | Mặc định | Tác dụng |
| --- | --- | --- |
| `PAPER_REPAIR_ENABLED` | `true` | Bật worker tải nến lịch sử |
| `PAPER_REPAIR_MAX_REQUESTS` | `8` | 1–20 request/chu kỳ |
| `PAPER_REPAIR_RETRY_SECONDS` | `300` | 30–3.600 giây giữa hai lần thử cùng lệnh |
| `PAPER_REPAIR_REFETCH_BARS` | `0` | Page mặc định 250 nến, tối đa 1.000 |
| `PAPER_BACKFILL_TAIL_BARS` | `0` | Chép cả frame có sẵn; số dương giới hạn tail |

Nhãn feedback đã bị quarantine không được sửa ngược để biến kết quả quá
khứ thành dự báo prospective. Backfill vẫn phục hồi lifecycle paper và
outcome được quan sát theo cơ chế lưu trữ hiện có.

## Thử nghiệm dự báo trên tín hiệu mới

Alpha.17 so sánh model có nhãn bổ sung với đối chứng train gốc trên holdout
đã có. Alpha.18 cho phép đóng băng chính cặp này và ghi dự báo cho tín hiệu
paper xuất hiện **sau** khi đăng ký thử nghiệm.

- Đăng ký một `run_id` Alpha.17 có đủ hai cặp head candidate/control và
  audit hợp lệ. Kiểm tra role, run, strategy, policy, target, schema, thời
  gian train, payoff metadata và SHA256. Kết quả retrospective có thể là
  improved/inconclusive/regressed: forward trial là một giả thuyết mới,
  không phải quyền thay model active.
- Copy model vào thư mục `forward_trials` cạnh `candidate_dir`, đóng băng
  metadata, ngưỡng, runtime và fingerprint code. Mỗi file model tối đa
  16 MiB. Kiểm tra hash kể cả khi booster đã cache; thay file/code/runtime
  giữa kỳ sẽ chặn dự báo mới thay vì trộn hai phép thử.
- Một kỳ nhận mẫu cố định **14 ngày**, một trial active cho mỗi
  strategy/policy/target. Một model pair chỉ được đăng ký một lần; không
  dời cửa sổ hay restart cùng pair để bỏ giai đoạn xấu.
- Dùng feature snapshot bất biến của Alpha.13. Ghi cả hai dự báo trước khi
  tracker resolve outcome, tối đa 50 setup/chu kỳ, batch inference một
  thread. Không train hay gọi thêm API thị trường cho trial.
- Kiểm tra lại thời điểm sau inference và sau khi có write lock: signal
  mới, chưa qua candle boundary, chưa fill/exit và chưa có label. Không
  dựng lại dự báo bị thiếu từ outcome hay từ indicator tính sau này.
- Mẫu số là **mọi setup paper được tạo trong kỳ** có signal thuộc kỳ và
  đúng strategy/policy, kể cả setup thiếu cặp dự báo. Chỉ chấm nhãn
  `paper_tracker_observation` nhất quán và đã quan sát, sau khi hết toàn
  bộ horizon. Rejected shadow và historical proxy không góp bằng chứng.
- Tối đa 5.000 setup/kỳ. Vượt ngân sách, thiếu forecast, label quarantine,
  sai provenance hay không đạt độ phủ đều chặn `review_ready`. Không lấy
  riêng các lệnh đã đóng nhanh làm đại diện cho cả kỳ.

Chỉ kết luận sau khi hết kỳ nhận mẫu, mọi horizon đã kết thúc, **100%**
setup có cặp dự báo và nhãn hợp lệ, đồng thời đạt ngưỡng Alpha.17: tối thiểu
60 mẫu, 20 filled, 20 mốc tín hiệu, span 7 ngày, đủ hai lớp fill/profit.
Trước đó báo số lượng/độ phủ, không tuyên bố model thắng sớm.

So sánh dùng cùng joint Brier, cân bằng theo signal-time, đệm phân tán và
các guard fill/profit Brier, utility MAE, opportunity utility của Alpha.17.
Ngưỡng được đóng băng lúc đăng ký. Đệm là quy tắc vận hành, không phải
khoảng tin cậy; opportunity utility chưa phải lợi nhuận danh mục. Các
mốc có thể tương quan và setup chỉ là phần được scanner hiện có chấp nhận.
Đối chứng là model train gốc cùng run, không nhất thiết là incumbent.

Registry, cặp forecast và report có fingerprint và trigger cấm update/delete.
Report cuối được trả lại nguyên trạng khi gọi lặp. Dashboard chỉ đọc báo
cáo đã cache; daily maintenance cập nhật sau feedback resolver.

```powershell
python learning_cli.py learning-efficacy-status
python learning_cli.py forward-trial-start --run-id "RUN_ID_TU_BAO_CAO"
python learning_cli.py forward-trial-status
python learning_cli.py forward-trial-report
```

Nếu chưa có control hợp lệ, giữ scanner chạy và chờ economic training đủ
điều kiện Alpha.17; không cần force train để nâng cấp phần sửa tracker.
Để dừng trial, giữ audit:

```powershell
python learning_cli.py forward-trial-stop --reason "Dừng để kiểm tra dữ liệu"
```

`FORWARD_TRIAL_ENABLED=false` ngừng capture mới, không dịch cửa sổ đã
đăng ký. Thay runtime/code giữa kỳ nên dừng trial và dùng một cặp model
mới cho kỳ sau. Giữ cả SQLite và thư mục frozen model khi chuyển máy;
đường artifact được lưu tuyệt đối nên cần giữ đường dẫn tương ứng.

| Trạng thái report | Cách đọc |
| --- | --- |
| `collecting` | Còn trong kỳ nhận mẫu |
| `awaiting_horizons` / `awaiting_labels` | Chờ hết horizon / đủ nhãn |
| `incomplete_capture` | Kỳ có setup thiếu cặp dự báo; không được kết luận cải thiện |
| `invalid_evidence` | Có nhãn/snapshot sai hoặc đã quarantine |
| `budget_exceeded` | Toàn bộ kỳ vượt ngân sách, không cắt lấy nhóm có lợi |
| `insufficient_evidence` | Đủ độ phủ nhưng thiếu số mẫu/thời gian/đa dạng |
| `improved` | Qua so sánh prospective; `review_ready=true` |
| `regressed` / `inconclusive` | Kém hơn hoặc chưa chứng minh cải thiện |
| `stopped` | Người dùng đã dừng, audit vẫn còn |

Tất cả kết quả **advisory-only**, `auto_applied=false`. Alpha.18 không tự
promote/rollback model, không đổi ranking, entry/exit policy hay risk budget
và không gửi lệnh sàn. Các gate thay model shadow hiện có vẫn giữ nguyên.
Người dùng kiểm thử Alpha.18 trước khi tiếp tục phiên bản kế tiếp.

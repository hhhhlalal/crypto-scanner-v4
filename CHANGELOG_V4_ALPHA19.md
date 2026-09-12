# Alpha.19 — Giá mark cập nhật nhanh và quản lý model shadow

Phiên bản: `4.0.0-alpha.19-live-prices-model-governance`.

## Giá và bảng lệnh

Trước đây giá hiển thị phụ thuộc vòng intrabar 45 giây và dashboard đầy đủ
5 giây; monitor chỉ được khởi động sau lần quét đầu. Alpha.19 khởi động worker
giá ngay khi chạy scanner, dùng một WebSocket cho các hợp đồng paper đang chờ
entry, đang mở hoặc đang chờ bù nến. Mặc định tối đa 100 symbol, ưu tiên vị thế
đã khớp; `LIVE_PRICES_MAX_SYMBOLS` cho phép 1–500. Không phụ thuộc shortlist hiện tại.

| Thành phần | Nhịp / hành vi |
|---|---|
| Nguồn mark Binance USD-M | `@markPrice@1s` |
| Ghi SQLite | Gộp mỗi giây, chỉ giữ giá mới nhất theo timestamp của sàn |
| Bảng lệnh và PnL | `/api/v1/live-board`, polling 1 giây sau mỗi phản hồi, cache chung tối đa 0,5 giây |
| REST dự phòng | Một request bulk mỗi 5 giây khi WebSocket không có giá hợp lệ trong 4 giây |
| Giá cũ | Sau 15 giây; tuổi giá tiếp tục tăng nếu HTTP mất kết nối |
| Dashboard/report/timeline đầy đủ | Giữ nhịp 5 giây |
| Reconnect | Backoff tối đa 30 giây, heartbeat, giới hạn kích thước message |

Các nhịp trên là cấu hình; độ trễ thực tế còn phụ thuộc kết nối và máy chạy.
Giá là **mark price**, có thể khác giá khớp gần nhất trên biểu đồ của sàn.
Stream tuân theo [tài liệu Binance Mark Price Stream](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/market):
endpoint `/market/stream`, subscription có đuôi `@markPrice@1s`; dữ liệu CM
không được dùng cho các hợp đồng USD-M.

Timestamp gốc của WebSocket/REST được giữ nguyên. Giá đến muộn, quá cũ,
không hữu hạn, sai hợp đồng hoặc ở tương lai quá 2 giây bị loại. Cache REST
không được gắn lại thời gian mới. Phản hồi dashboard chậm không đưa bảng lệnh
về snapshot cũ. UI hiển thị nguồn WebSocket, REST dự phòng hoặc giá tham khảo.

Giá/PnL/equity hiển thị cập nhật trong lúc tracker chờ bù nến. Việc xác nhận
entry/TP/SL, outcome, sổ vốn và điều kiện cấp vốn vẫn dùng các đường hiện có.
Mark stream không tạo fill hay nhãn huấn luyện. Chấm điểm và annotation được
chạy qua thread để không giữ event loop mạng trong lúc tính toán.

Luồng nhanh hiện hỗ trợ Binance/BinanceUSDM **USDT perpetual production**.
Sandbox, sàn khác, hợp đồng inverse/delivery tiếp tục dùng nguồn quan sát cũ,
được hiển thị là giá tham khảo; không trộn giá production vào sandbox.
Không cần API key để nhận mark price công khai. `LIVE_PRICES_ENABLED=false`
tắt worker nhanh; dashboard vẫn đọc được snapshot cũ và báo tuổi giá.

## Quản lý model

Alpha.18 so sánh candidate học thêm với control được train lại từ dữ liệu gốc.
Alpha.19 bổ sung thử nghiệm **candidate với incumbent đang hoạt động**. Hai
kiểu bằng chứng được lưu riêng; không biến control Alpha.18 thành incumbent.
Cả hai chỉ dự báo shadow trên các setup được chiến lược hiện tại chấp nhận.

1. `model-governance-start --run-id ...` đóng băng candidate và incumbent.
   Model, metadata, feature schema, tham số gate, policy và target được ràng buộc
   với registry và trial. Mỗi candidate chỉ có một kỳ thử trong scope.
2. Nhận tín hiệu mới trong 14 ngày; ghi cả hai dự báo trước fill/outcome.
   Chấm bằng cơ chế Alpha.18: mọi setup trong kỳ phải có dự báo và outcome hợp lệ,
   horizon phải kết thúc; mặc định tối thiểu 60 mẫu terminal / 20 filled, 20 thời điểm tín hiệu,
   trải ít nhất 7 ngày và có đủ hai lớp. Thiếu dự báo vẫn nằm trong mẫu số.
3. Candidate phải vượt sai số xác suất kết hợp và các giới hạn sai số từng head,
   sai số utility, utility trên cơ hội; đồng thời qua gate historical/payoff/efficacy
   hiện có. Historical incumbent phải đúng run và hash với incumbent trong trial.
   Giá cũ/thiếu, lệnh đang bù nến, feedback paper đã đến hạn còn tồn đọng trong 30 ngày
   hoặc producer giá offline đều chặn thay model.
4. Khi đủ điều kiện, scanner tự thay **bundle shadow** bằng một transaction.
   Bốn file model/metadata được ghi và kiểm tra trước khi đổi con trỏ; transaction
   cũng ghi audit. Incumbent trước được giữ lại.
5. Một kỳ monitor 14 ngày mới bắt đầu, chỉ nhận các dự báo prospective của kỳ đó.
   Rollback chất lượng cần incumbent trước thắng candidate theo gate so sánh ngược
   và dữ liệu khỏe. Không tái sử dụng cohort đã chọn candidate để kết luận rollback.
   File bundle đang hoạt động bị hỏng thì rollback sang bản trước đã kiểm tra.
   Nếu không còn bản hợp lệ, predictor ngừng annotation và báo lỗi.

Scanner kiểm tra registry mỗi 30 giây, chấm cohort đang thu thập tối đa một lần
mỗi 5 phút; `model-governance-check` yêu cầu chấm ngay. Một khóa đồng bộ bảo vệ reload/annotation
để không trộn hai head trong bộ nhớ. Lần train mới vẫn lưu candidate khi registry
đã được quản lý; không có đường tự copy đè incumbent để vượt thử nghiệm.
`model-governance-check` chạy cùng cơ chế kiểm tra và có thể thực hiện chuyển đổi
shadow khi đủ gate; `model-governance-status` chỉ đọc.

Registry nằm cạnh đường dẫn fill model với hậu tố `.registry.sqlite3`;
bundle nằm trong `shadow_bundles/`. Giữ nguyên cả thư mục này khi chuyển máy.
Trước khi có registry, active model kiểu cũ vẫn đọc được. Từ lần publication
Alpha.19 đầu tiên, các thành phần phải đọc con trỏ registry; không nên suy ra
model active từ nội dung file legacy. Đừng xóa registry để đổi model.

Nếu process ngắt giữa đăng ký trial và commit registry, chạy lại cùng lệnh
đăng ký sẽ tiếp tục kỳ cũ, giữ nguyên thời gian bắt đầu và phần mẫu bị thiếu.
Dừng thử nghiệm không mở lại kỳ nhận mẫu của cùng candidate. Thay cấu hình gate
hoặc engine giữa kỳ sẽ chặn tiếp tục quản lý để tránh thay tiêu chí sau khi thấy kết quả.
Kết thúc monitor với ít mẫu/chưa rõ cải thiện chỉ có nghĩa kỳ theo dõi đã hết,
không phải chứng minh model đã tốt hoặc có lợi nhuận.

## Cập nhật và chạy

Dừng scanner/dashboard đang chạy, cập nhật source rồi khởi động lại cả hai:

```powershell
git pull --ff-only origin main
python -m pip install -r requirements.txt
python learning_cli.py --version
python main.py
```

Mở dashboard bằng cách đang dùng ở các phiên bản trước. Hard refresh trang
(`Ctrl+F5`) để tải JavaScript mới. Đối với lệnh đang mở, kiểm tra nguồn giá và
tuổi giá dưới từng hàng: giá/PnL cần thay đổi mà không phải đợi một vòng scan.

Để mở thử nghiệm model sau khi dữ liệu ổn định và đã có incumbent hợp lệ:

```powershell
python learning_cli.py train-economic --candidate-only
python learning_cli.py model-governance-start --run-id RUN_ID_VUA_TRAIN
python learning_cli.py model-governance-status
```

Lệnh train trả về `run_id`. Không dùng `--force` để vượt yêu cầu bằng chứng.
Candidate trước Alpha.19 có thể thiếu định danh historical incumbent; khi đó gate
`historical_incumbent_identity_unavailable` yêu cầu train một candidate mới với
Alpha.19. Nếu chưa có incumbent hợp lệ, tiếp tục quy trình train/gate shadow hiện có
đến khi có model trước khi mở thử nghiệm incumbent.

```powershell
python learning_cli.py model-governance-check
python learning_cli.py model-governance-stop --reason "tam dung de kiem tra"
python learning_cli.py model-governance-rollback --reason "khoi phuc ban truoc"
```

Các lệnh chỉ quản lý model economic shadow, không thay champion/challenger của
entry/exit policy lab và không đặt lệnh thật. Giữ nâng cấp từng phiên bản;
Alpha.20 chờ xác nhận kết quả Alpha.19.

## Kiểm định

Regression Python, contract API, real LightGBM candidate/incumbent và thử nghiệm
prospective chạy với dữ liệu tổng hợp. Test socket/REST kiểm tra disconnect,
subscription, timestamp và batching; test JavaScript chạy các hàm dashboard thật
để kiểm tra phản hồi đến sai thứ tự, tuổi giá khi offline và tạm dừng tab.
Môi trường phát triển không phân giải được DNS WebSocket Binance, nên chưa đo
được độ trễ mạng thực tế tới sàn; cần kiểm tra tuổi giá trên máy đang chạy bot.

```text
python -m unittest discover -s tests -v
node --test tests/test_dashboard_prices.js
python -m compileall -q .
node --check app_dashboard/static/app.js
git diff --check
```

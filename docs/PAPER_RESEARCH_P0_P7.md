# Kiểm định chiến lược paper theo từng thay đổi

Nhóm P0 đến P7 ở đây là lộ trình thử nghiệm ngày 14/12/2026. Các số này độc lập với tên các phiên bản Alpha trước đây. Các lệnh dưới đây chỉ dùng dữ liệu công khai hoặc tệp cục bộ. Giữ nguyên một lần vào vị thế, không DCA, giới hạn vốn và cụm tương quan. Không có lệnh giao dịch thật hoặc thao tác tự kích hoạt mô hình.

## P0. Dữ liệu học và thời gian

Sao lưu SQLite khi tiến trình ghi đã dừng hoặc dùng SQLite backup trước khi nâng cấp. LearningStore tự thêm cột. Bản ghi mới có `decision_snapshot_version=1` và các cột `decision_*`. Không sao chép chi phí đã quyết toán hay độ sâu khi khớp sang đặc trưng quyết định cũ. Bộ học hiện tại xem những giá trị không thể phục hồi là thiếu. Mô hình kinh tế có chính sách dữ liệu cũ sẽ bị từ chối khi nạp lại. Bộ kiểm định mới ở P6 chỉ dùng mẫu có phiên bản.

Thời điểm hết hạn theo báo giá nằm ở `terminal_at_ms`. Thời điểm biết kết quả nằm ở `terminal_known_at_ms`. Lệnh chưa khớp giữ `exit_time_ms` trống. Với nến, thời điểm nhãn sẵn sàng vẫn tính tới cuối nến. Replay giữ đồng hồ của nến 1 phút và mốc lấy dữ liệu. Luồng RSI mới từ chối thiếu mốc bắt buộc. Phương pháp 5 phút cũ không được gán mốc 1 phút giả.

## P1. Thu riêng quyết định RSI

Chạy tại thư mục gốc của repo trong môi trường đã cài requirements.txt. Dùng đường dẫn mới cho mỗi lần chạy.

```powershell
python portfolio_research.py capture --scalp-rsi --symbols BTC/USDT ETH/USDT --seconds 60 --output data/rsi-001
```

Mỗi phút đánh giá cùng hàm RSI đa khung như scanner, trước khi xếp hạng, trên danh sách mã đã chỉ định. Giữ cả lần bị loại, nến 1 phút đã đóng và báo giá công khai. Đây là phép thử đường truyền và quyết định. Không thể dùng một phiên 60 giây để đánh giá lợi nhuận. Nếu `receipt.json` ghi `incomplete_capture` hoặc mã thoát khác 0, xem `blocking_reasons` và thu lại. Chỉ tăng thời lượng sau khi kiểm tra dung lượng và ngân sách sự kiện. Không ghép các lần thu độc lập thành một phiên liên tục. Phiên chia tệp của `ops.phase_b_session` vẫn dùng bộ ba phương pháp cũ và hai sổ đối chứng giống nhau.

## P2 đến P5. So sánh hai nhánh

```powershell
python portfolio_research.py replay --cohort data/rsi-001/cohort --baseline examples/paper/baseline.json --candidate examples/paper/cancel_on_stop.json --output data/replay-001
```

Mỗi nhánh có SQLite riêng. Chạy lại với đúng một thay đổi mỗi lần và thư mục kết quả mới. Ví dụ thay nội dung tệp ứng viên riêng bằng `{"cost_filter":"target"}`. Đọc `report.json`, các trường `branches`, `stress`, `coverage`, `branch_comparison` và số lần từng điều kiện chặn khớp trong `rejections`. Một cơ hội có thể gặp nhiều báo giá bị chặn.

| Trường JSON | Giá trị cho một lần thử | Quy tắc |
|---|---|---|
| cost_filter | target | Chỉ thử khớp khi mục tiêu theo tỷ lệ chốt dự kiến đủ bù phí, trượt giá và funding ước lượng một giờ. |
| cost_filter | partial_then_entry | Đòi hỏi kịch bản phần còn lại quay về giá vào vẫn dương. Đây là điều kiện khắt khe cần so sánh riêng. |
| regime_filter | method_alignment | Đòi hỏi đúng xu hướng cho RSI, breakout hoặc dòng lệnh. Sweep dùng thị trường đi ngang. Bỏ biến động cao và thiếu dữ liệu. |
| entry_filter | cancel_on_stop | Nếu bid xuyên SL của LONG hoặc ask xuyên SL của SHORT trước khớp thì hết hiệu lực. Đếm riêng stop_before_fill. |
| entry_filter | next_1m_break | Chờ nến 1 phút kế tiếp đóng trên đỉnh kích hoạt LONG hoặc dưới đáy SHORT. Chỉ dùng cohort RSI có nến liên tục. |
| stop_rule | structure | Giữ mục tiêu, dùng cực trị 5 phút cộng biên lớn nhất giữa 0,1 ATR, spread và một bước giá. Tính lại khối lượng. |
| exit_rule | full_tp1 | Thoát toàn bộ tại lần đầu đạt TP1. |
| exit_rule | stall_5m | Thoát sau 5 phút nếu mức thuận lợi nhất chưa đạt 0,2R. |
| exit_rule | trail_after_tp1 | Sau chốt một phần, chỉ siết SL cách báo giá có thể thoát 1R. SL mới áp dụng từ báo giá sau. |

Hai nhánh dùng cùng `order_latency_ms` trong hợp đồng. Kịch bản bất lợi cộng thêm `stress.order_latency_ms`. Độ trễ xử lý `stress.latency_ms` đứng riêng. Bản thu RSI mặc định thử cộng 250 ms mỗi loại ở mức cộng 6 và 12 điểm cơ bản. Chỉ chấp nhận báo giá có thời gian sàn từ lúc lệnh có hiệu lực. Chi phí dự kiến là bộ lọc, kết quả cuối lấy từ sổ đã tính quy mô khớp thực tế. Funding ước tính còn thiếu chứng từ quyết toán sẽ chặn kết luận kinh tế.

## P6. Học ngoại tuyến

```powershell
python portfolio_research.py shadow-walk --database data/replay-001/base/baseline/ledger.db --strategy scalp-single-entry-v1 --output data/walk-001.json
```

Lệnh mở nguồn ở chế độ chỉ đọc và nâng cấp một bản sao tạm. Với swing, dùng cơ sở dữ liệu paper của swing và bỏ cờ strategy nếu dùng chiến lược mặc định. Cờ `--policy` chỉ định chính sách đã ghi trong DB. Mỗi cửa sổ train cần đủ số mẫu kết thúc, số lệnh khớp, số ngày và có cả hai lớp. Mặc định lần lượt là 300, 200 và 30 ngày. Thiếu dữ liệu trả mã 1. Không nới ngưỡng để dùng thử.

Hai hồi quy logistic ước lượng xác suất khớp và xác suất có lãi sau khi khớp. Mô hình mức lời lỗ có điều kiện dùng dữ liệu train. Ba cửa sổ phát triển bắt đầu tại 55%, 65%, 75% số mốc quyết định. Loại nhãn chưa sẵn sàng tại biên. Chỉ truyền `--holdout` một lần sau khi khóa giả thuyết để xem 15% cuối. Thay đổi giả thuyết sau khi xem cần một tập cuối mới.

`delta_r_per_setup` là chênh lệch trên toàn bộ cơ hội ảo, tính bằng R và cho điểm 0 khi bỏ qua. Kết quả này chưa xét cạnh tranh vốn và điều chỉnh sổ đến muộn. Không dùng làm PnL của danh mục. Không trộn dữ liệu giả lập với dữ liệu quan sát.

## P7. Đánh giá độ ổn định

```powershell
python portfolio_research.py stability --report data/replay-001/report.json --daily-cost-usdt 0.15 --output data/stability-001.json
```

Thay 0.15 bằng chi phí vận hành thực mỗi ngày của một hệ thống. Tính một lần trên mỗi ngày UTC được đại diện, kể cả ngày đầu/cuối chỉ có một phần dữ liệu. Báo cáo đo khoảng 30 ngày cuốn chiếu, mức tập trung lãi vào 5 ngày tốt nhất và số ngày chưa phục hồi theo lãi đã đóng. Một ngày không có bản ghi quan sát không được biến thành ngày hòa vốn. Một bản tin trong ngày cũng chưa chứng minh phủ đủ cả ngày.

Muốn đối chiếu ngưỡng P9, truyền `--registration` trỏ đến JSON đăng ký trước đúng kỳ. Thiếu hồ sơ, khoảng trống, sổ chưa kết toán hoặc cận dưới sau chi phí không dương đều có thể trả `blocked` và mã 1. Khi đạt cũng chỉ trả `diagnostic_only`. Quy trình đăng ký, holdout và forward của repo vẫn là nơi quyết định tính hợp lệ của bằng chứng.

## Chạy kiểm tra

```powershell
python -m pytest -q tests/test_paper_only_guard.py tests/test_decision_inputs.py tests/test_scalp_observation.py tests/test_replay_policy.py tests/test_candle_context.py tests/test_replay_entry.py tests/test_replay_exit.py tests/test_shadow_walk.py tests/test_paper_stability.py
```

Không dùng kết quả test kỹ thuật để suy ra tỷ suất lợi nhuận. Để so sánh các chiến lược cần dữ liệu công khai thực, đối soát tài khoản, funding và thử nghiệm kỳ sau trên phiên bản đã khóa.

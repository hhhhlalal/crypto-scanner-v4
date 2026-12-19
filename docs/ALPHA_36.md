# Alpha.36 · Vùng WAVE và khả năng cấp vốn SCALP

Mục tiêu của bản PAPER này là nhìn thấy tín hiệu bị loại ở bước nào và kiểm tra liệu giá dự kiến có thể khớp với số vốn cho phép. Tỷ lệ R:R tại TP1 chỉ là điều kiện của kế hoạch. Dời SL, hết hạn, phí thực tế và funding có thể khiến kết quả khi đóng khác dự toán.

## Thay đổi khi cập nhật

| Biến | Mặc định | Tác động |
| --- | --- | --- |
| `WAVE_MIN_ZONE_ATR` | `0.10` | Khi `MIN_NET_RR > 0`, loại vùng WAVE có toàn bộ chiều rộng nhỏ hơn 0,1 ATR sau khi kiểm tra hai mép. Đặt `0` để tắt riêng giới hạn chiều rộng. |
| `SCALP_CAPITAL_PREFLIGHT` | `true` | Với tài khoản PAPER và cổng ròng đang bật, kiểm tra quy tắc sàn trước khi tạo lệnh. Đặt `false` để tắt kiểm tra này và chế độ chờ độ sâu cho tín hiệu mới. |
| `PLAN_POLICY_VERSION` | `rr-guard-v1` | Cấu hình hiện có được giữ nguyên. Bổ sung lựa chọn `rr-adaptive-exit-v1` cho WAVE. |

Các lệnh đã đăng ký giữ thông số đã ghi. Bản cập nhật không viết lại tín hiệu hoặc số dư cũ. Lọc vùng hẹp có thể làm **giảm** số đăng ký. Không nới vùng, kéo SL sát hơn hay tăng khối lượng để qua cổng.

### WAVE

Nếu chốt một nửa tại 0,8R và phần còn lại ở TP1 bằng 1,5R, tổng chỉ đạt 1,15R trước phí. Với ngưỡng 1,2R, entry ở tâm vùng mẫu đã không đủ. Scanner cảnh báo lúc khởi động khi tổng dự kiến ở TP1 mẫu nhỏ hơn hoặc bằng ngưỡng. Việc xét từng lệnh vẫn dùng SL, TP1, spread, phí, trượt giá, dự toán funding bất lợi và tỷ lệ chốt của lệnh đó.

Để thử nhánh `adaptive_exit_only` của [Alpha.35](ALPHA_35.md), có thể dùng cấu hình sau trên một bản PAPER riêng. Biến tỷ lệ chốt cũng ảnh hưởng đến SCALP nên ví dụ này cô lập WAVE.

```dotenv
TRADING_MODE=SWING_ONLY
PLAN_POLICY_VERSION=rr-adaptive-exit-v1
PLAN_PARTIAL_TP_R=0.8
PLAN_PARTIAL_TP_FRACTION=0.5
MIN_NET_RR=1.20
WAVE_MIN_ZONE_ATR=0.10
```

Mốc 0,8R là mốc sớm nhất. Bot dời mốc chốt đầu nếu cần để đạt R:R trên cả hai mép, rồi cố định mốc lúc đăng ký. Nếu giá tới TP1 trước mốc đó, bot chốt toàn bộ tại TP1. Nhánh này giữ cách xác nhận qua tâm, không bật xác nhận đảo chiều hoặc xếp hạng theo đồng thuận 15m/1h. `rr-adaptive-v1` vẫn là nhánh thử nghiệm riêng có thêm xác nhận đảo chiều.

### SCALP

1. Khi cần, scanner lấy lại nến một lần cho danh sách đã chọn và tính lại tín hiệu. Một nến 1m đã cũ ngay tại mốc lấy dữ liệu cũng cần được kiểm tra lại. Nến mới phải đóng và còn xác nhận đúng hướng.
2. Với cổng ròng, bot lấy phần giao của vùng đã xem trước và vùng đạt R:R lúc đăng ký, làm tròn hai mép vào trong theo bước giá, rồi tính lại tâm. Nếu chỉ còn một bước giá hợp lệ thì chính giá đó là tâm. Giá gốc vẫn có trong bản ghi.
3. Khi quy tắc hợp đồng có nguồn và đúng thời điểm, bot dùng bộ tính khối lượng PAPER để kiểm tra giới hạn vốn. Nếu ngay cả mức tối đa có thể đạt trong vùng sau bước lượng, kích thước hợp đồng và trần sàn cũng dưới mức tối thiểu, bot ghi `rejected_exchange_rules` và lý do. Không tạo vị thế hoặc giữ tiền. Dữ liệu thiếu hoặc cũ được đánh dấu `unverified` và vẫn chịu kiểm tra cấp vốn lúc khớp.
4. Với SCALP phiên bản 2 đã qua kiểm tra sơ bộ, bot đợi báo giá mới nếu thiếu khối lượng hoặc phần thanh khoản được phép sử dụng còn dưới mức tối thiểu. Chỉ ghi sự kiện `ENTRY_DEPTH_WAIT` một lần cho mỗi tín hiệu. Báo giá trùng không thể kích hoạt lại. SL, TP, thời hạn và kiểm tra R:R ở giá khớp vẫn có hiệu lực. Bộ cấp vốn kiểm tra lại rủi ro, tương quan, ký quỹ và các giới hạn tài khoản.

## Cách đọc số liệu

Chạy từ thư mục gốc trên bản sao SQLite. Thay mốc minh họa bằng thời điểm đổi phiên bản, tính bằng mili giây UTC.

```sh
python learning_cli.py rr-audit --db snapshot.db --split-at-ms 1764547200000 --output periods.json
python learning_cli.py rr-guard-replay --db snapshot.db --output guards.json
```

| Mục trong JSON | Câu hỏi trả lời được |
| --- | --- |
| `first_decisions.before` và `first_decisions.after` | Có bao nhiêu ý định đầu tiên bị từ chối, kể cả khi không tạo lệnh? Xem `outcomes.rejected_width`, `invalid_atr`, `rejected_rr`, `rejected_exchange_rules` và `reasons` cho các nguyên nhân đồng thời. |
| `after.WAVE.below_tenth_atr` | Có bao nhiêu vùng **đã đăng ký** hẹp dưới 0,1 ATR? Số này không phải số lần cổng từ chối. |
| `after.WAVE.comparison.width_comparison` | Trong số vùng đã qua R:R theo từng nhánh, bao nhiêu vùng quá hẹp? `too_narrow_after_rr` tính trước khi cần nến tương lai. So `with_floor` với `without_floor` trên cùng mẫu có ATR, nến và kết quả quyết toán dùng được. Tín hiệu bị từ chối nhận 0R và vẫn nằm trong mẫu. |
| `after.SCALP.centres_by_snapshot` | Tâm có nằm ngoài vùng ở phiên bản cũ hay mới? Đếm cả lệnh chờ và lệnh mở. |
| `after.SCALP.price_grid` | Trong các vùng đã đăng ký, bao nhiêu vùng chứa ít nhất một bước giá hợp lệ, không còn bước giá (`no_executable_tick`) hoặc thiếu bước giá lịch sử (`unknown_tick`)? Chỉ kiểm tra hình học theo quy tắc đã lưu. |
| `after.SCALP.depth_wait` | Trong các tín hiệu từng chờ độ sâu, bao nhiêu đã khớp, được cấp vốn, hoặc hết hạn? |
| `factorial.gate_diagnostics` | Trên vùng **gốc** trước cổng với đủ chi phí lúc quyết định, ba cách chốt cố định, thích ứng và toàn bộ để lại bao nhiêu vùng? Xem ngay cả khi chưa có nến tương lai. Dữ liệu cũ thiếu ngưỡng chiều rộng dùng ngưỡng lịch sử bằng 0. |
| `factorial.cohorts` và `factorial.skipped` | Có bao nhiêu cơ hội đã đủ nến, đúng thời gian và có thể so sánh theo cặp? `missing_bars` là thiếu bảng nến, `incomplete_bars` là thiếu chuỗi nến liên tục. |

Ma trận [2×2](ALPHA_34.md) nhận cả `confirmed-partial-v1` và hai nhánh thích ứng khi cổng ròng bật, tách theo cấu hình đã lưu. A và B dùng cổng cũ. C và D dùng chung quyết định và vùng của cổng đã ghi, kể cả khi cổng đó xét chốt một phần. A và C chốt 50% ở 0,8R. B và D giữ đến TP1. D đo tác động đổi cách thoát trong cùng vùng đã ghi. Để tính lại vùng theo cách thoát khác từ đầu, xem `gate_diagnostics`. So sánh tổng hợp `all.rr_guard` giữ quy ước Alpha.35 để đối chiếu lịch sử.

Không gộp kết quả của các cấu hình khác nhau. So R ròng trên mỗi tín hiệu, số vị thế được cấp vốn, mức sụt giảm tài khoản và số ngày độc lập trước khi quyết định thử chính sách mới. Replay nến không mô phỏng phân bổ vốn, xếp hạng toàn thị trường hoặc khớp SCALP theo râu nến.

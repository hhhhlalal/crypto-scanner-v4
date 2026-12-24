# Alpha.37B · Nhật ký quyết định và đo tải PAPER

Mục 04–06 của [kế hoạch Alpha.37–40](ALPHA_37_40_PLAN.md), từ [main sau #218](https://github.com/hhhhlalal/crypto-scanner-v4/commit/5751e8b2db9ad8a06b7e544f763a7e9c8f94bb28). Các bộ ghi đều mặc định tắt. Mã nguồn này chưa qua cửa sổ theo dõi 24–48 giờ. Giữ A và chưa mở Alpha.38.

## Trước khi thu

Kiểm tra cấu hình hiệu lực của tiến trình, kể cả biến môi trường. Giá trị mặc định của kho là rr-guard-v1. Đối chứng A trong kế hoạch dùng rr-adaptive-exit-v1, xác nhận retest, ngưỡng R:R ròng 1,2 và vùng WAVE tối thiểu 0,10 ATR. Chỉ dùng dữ liệu công khai, tài khoản PAPER riêng 100 USDT, rủi ro tối đa 1%, ký quỹ tối đa 2,2%, tối đa 1% độ sâu. Giữ kiểm tra điều kiện vốn SCALP, không DCA, không tự thăng hạng mô hình.

Đoạn sau chạy độc lập trên dữ liệu nhân tạo từ thư mục gốc, dùng bash và thư mục tạm. Dùng cùng một tệp kiểm tra và thay PYTHONPATH để đối chiếu các checkout. Không thay cấu hình của máy đang chạy.

~~~bash
export SCANNER_SKIP_DOTENV=1 NTFY_ENABLED=false LEARNING_AUTO_PROMOTE=false
export PLAN_POLICY_VERSION=rr-adaptive-exit-v1 PLAN_PARTIAL_TP_R=0.8 PLAN_PARTIAL_TP_FRACTION=0.5
export PLAN_REQUIRE_RETEST_CONFIRMATION=true MIN_NET_RR=1.20 WAVE_MIN_ZONE_ATR=0.10
PYTHONPATH="$PWD" python benchmarks/paper_observer_check.py > /tmp/base37.json
PYTHONPATH="$PWD" python benchmarks/paper_observer_check.py --observe > /tmp/observed37.json
cmp /tmp/base37.json /tmp/observed37.json
python -m pytest -q tests/test_alpha37b.py tests/test_paper_eligibility.py tests/test_paper_swing_clock.py
~~~

Ngày 20/12/2026, dùng mã gốc 5751e8b ở lần đầu và mã mới ở lần sau, kết quả khớp trên 10 ID LONG/SHORT, 10 snapshot đầu, 10 vị thế đóng, 110 bút toán và số dư. Đối chiếu giá, giờ, lượng, SL/TP, trạng thái, tiền, không so thời gian ghi máy. Diễn tập trên bản SQLite tạm khác bằng cách chạy mã mới cho 10 lệnh, tắt đo và mở lại bằng mã gốc để ghi thêm 10 lệnh. Sổ đối soát được ở cả hai mốc, giữ nguyên 110 dòng đầu trong tổng 220 dòng. Không cần migration sổ tiền.

## 04 · Đọc phễu và R6

Trong môi trường thử, tạo sẵn thư mục riêng. Mỗi lần chạy dùng một tệp mới. Tránh dùng chung tệp giữa hai tiến trình. Không đặt các đường dẫn dưới đây trùng LEARNING_DB_PATH. Dùng lệnh khởi động PAPER hiện hành.

| Phiên | Biến môi trường | Mục đích |
| --- | --- | --- |
| Đo nền | PAPER_METRICS_PATH=data/baseline-observations.db | Chỉ lưu số đo của vòng quét |
| Đo đầy đủ | PAPER_OBSERVATION_PATH=data/trial-observations.db | Nhật ký WAVE, vòng quét và độ trễ khớp |
| Quay lui | Bỏ cả hai biến rồi khởi động lại | Giữ lại sổ và tệp nghiên cứu |

Đọc trên bản sao nhất quán của cùng phiên PAPER. Tham số cuối có thể bỏ nếu chưa đo nền.

~~~bash
python -m learning.evaluation.paper_observations data/trial-observations.db data/paper-copy.db --baseline data/baseline-observations.db
~~~

- Mỗi scan_id gắn với sàn, phiên bản chiến lược, policy, khung và mốc thu. Quét lại cùng khóa chỉ ghi một lần. Lượt xét sau giữ nguyên paper_rr_opportunities đầu tiên. Có lý do cho mã thiếu TA hoặc điểm, danh sách ID lệnh chặn, thứ hạng trước giới hạn sổ lệnh, trước giới hạn setup và thứ tự chuyển đăng ký. Thiếu hạng hoặc chi phí được lưu null.
- Trước lọc và được chọn đếm theo lượt. Đăng ký, chạm, xác nhận, khớp, cấp vốn và đóng đếm theo ID đã đăng ký. Báo cáo đọc trạng thái tại lúc lấy bản sao, không suy thứ tự từ râu nến. Không ghép bản sao đến từ phiên khác.
- R6 dùng lần đầu có hướng hợp lệ mỗi mã và giờ đóng nến. So giá đóng với nến đúng 12 giờ sau, theo điểm cơ bản. So riêng với luôn LONG, luôn SHORT trên cùng mã và với các mã NEUTRAL cùng lượt, cùng giờ đóng, loại tài sản do sàn công bố và nhóm ATR/giá rộng 1 điểm phần trăm. Báo trung bình theo tín hiệu và theo ngày UTC. Đây là phép đo hướng trước chi phí. Không dùng để suy lãi giao dịch.
- Giờ nhận là lúc ứng dụng có khung nến đã kiểm tra, được giữ khi dùng lại cache. Thiếu đồng hồ, nguồn vào chưa đóng hoặc nhận muộn bị loại khỏi phép đo. Thiếu lớp tài sản hoặc bất kỳ nhãn nào của nhóm ghép thì bỏ so sánh nhóm đó, không chọn lại dựa trên kết quả. Null nghĩa là thiếu bằng chứng. Kiểm tra missing và losses trước khi đọc số trung bình.

## 05 · Độ trễ và L2

- timings_ms tách phút 0–14 theo UTC, có p50/p95/p99, số mẫu, số mã và tỷ lệ tái sử dụng TA. api_wait_sum cộng thời gian chờ của các yêu cầu chạy đồng thời. Các pha chi tiết nằm trong pha lớn, không cộng tất cả thành thời gian vòng quét. quote_queue, matching và db_wait lấy mẫu trong luồng khớp tại lúc xử lý. SQLite ghi nến và điểm được đo chung. FrameProbe trong learning/research/indicator_reuse.py chỉ dùng ngoại tuyến để thử tính lại khi đổi nến hoặc thiếu nến.
- Đối chiếu các cổng xác nhận, nến 1m cũ, R:R, bước giá, chờ độ sâu và từ chối vốn trong scalp, timings_ms.refresh và timings_ms.scalp. depth_wait_to_state đếm một lần mỗi ID, kể cả chưa hết hạn. SCALP dùng khoảng thời gian quét của nhật ký. Nếu có gián đoạn, kiểm tra mốc gốc trước khi quy kết.
- Chạy bộ ghi L2 riêng cho danh sách mã cần theo dõi. Dữ liệu ghi độc lập với bookTicker, không dùng để khớp hay tạo báo giá từ nến.

~~~bash
python -m ops.paper_depth data/public-l2.db BTC/USDT:USDT ETH/USDT:USDT --seconds 600
~~~

Giới hạn 8 mã, 256 sự kiện chờ, mỗi lần chạy tối đa 24 giờ. Mỗi bản tin depth5 lưu cả hai phía, U/u/pu, giờ sàn và giờ nhận. Đứt kết nối, tràn hàng đợi, đảo thứ tự, dữ liệu quá 2 giây, thiếu mức hoặc sai chuỗi được đánh dấu gap. Kiểm tra đồng hồ máy trước khi chạy. Thiếu dữ liệu hợp lệ hoặc lỗi ghi khiến lệnh thu trả lỗi. Nhật ký vòng quét giới hạn 32 lô chờ và 35 ngày. L2 giữ 24 giờ và giới hạn 512 MiB. Trần nhật ký quét và cách thu A/A không xoay tệp xem [44A](ALPHA_44A.md). Dọn bản ghi cũ khi ghi, tệp đã ngừng chạy không tự xóa. Theo dõi dung lượng, dự trù đủ chỗ trước khi thu và kiểm tra log cảnh báo mất dữ liệu.

## 06 · Điều kiện chạy thử và dừng

Sau CI, thu mẫu nền và mẫu đầy đủ cùng tải. So p95 theo phút 0 và ngoài phút 0, cùng số mã, tối thiểu 20 vòng mỗi nhóm mỗi phiên để hiển thị tỷ lệ. Số mẫu này là điều kiện báo cáo kỹ thuật. Kiểm tra thêm tải cache, tác vụ nền và độ trễ API. Trong 24–48 giờ ghi lại mức tăng dung lượng/ngày, mất hàng đợi, độ phủ, ID trùng và sai lệch sổ. Chưa đo thực địa thì để trống.

Nếu p95 tăng trên 10% ở nhóm tương đương, tắt đo và kiểm tra lại. Nếu lệch quyết định, mất sự kiện vốn, lệch sổ hoặc ảnh hưởng khớp, dừng thử ngay. Bỏ biến đo, dừng bộ ghi L2, giữ dữ liệu đã ghi và đối soát trước khi tiếp tục bằng bản tương thích. Không chép đè SQLite bằng bản sao cũ.

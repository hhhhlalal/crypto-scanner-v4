# P7 — Research console & PWA (Alpha.31)

Mở `/research` trên server dashboard hiện tại (standalone hoặc Agent Web).
Trang Training `/ml` có liên kết đến màn hình này. Chỉ có GET: không đặt lệnh,
khởi chạy training hoặc duyệt mô hình qua giao diện mới.

## Đã làm

- Dashboard responsive bằng tiếng Việt: ba giả thuyết P5, holdout cố định,
  cửa sổ forward, champion/challenger shadow, calibration theo regime,
  percentile độ trễ paper và hàng đợi.
- `/api/v1/research` đọc báo cáo đã lưu bằng SQLite `mode=ro`, `query_only`,
  transaction ngắn; truy vấn theo scope, chỉ lấy bản ghi mới nhất. Không tính
  bootstrap, quét toàn bộ lịch sử, tải model hoặc kiểm tra lại file archive.
  Không trả frozen holdout, đường dẫn artifact hoặc lỗi nội bộ.
- Cache backend 10 giây, poll frontend 10 giây, tối đa một request đồng thời,
  timeout 8 giây, hủy khi tab ẩn. Snapshot đảo thứ tự bị từ chối. Missing giữ
  `null`/`—`, không biến thành số 0.
- Freshness snapshot và telemetry tách riêng. Telemetry cần cả heartbeat và
  quote mới trong 15 giây; tương lai/cũ/thiếu đều không hiển thị như live.
  ECE/Brier, health và archive có nghĩa là **kết quả đã ghi nhận** tại thời
  điểm đánh giá, không phải phép đo lại khi mở trang.
- PWA manifest và service worker cùng origin, chỉ cache shell của `/research`.
  Không cache API, giá, báo cáo hoặc số dư. Offline vẫn mở được giao diện sau
  khi đã tải online; dữ liệu trên trang cũ được đánh dấu cũ. Reload offline
  không phục hồi báo cáo từ cache. Cache của các ứng dụng khác được giữ nguyên.
- Dùng cùng backend trên Windows/Android; không nhân bản engine, SQLite,
  matching hoặc training trên thiết bị người dùng. Không có DCA mới.

## Cách kiểm tra

1. Chạy dashboard theo hướng dẫn hiện có, mở `/research`.
2. DB chưa có thí nghiệm hiển thị “Chưa bắt đầu”; không tạo mẫu giả.
3. P5: chạy các lệnh trong [P5](P5_SCALP_RESEARCH.md) để lưu báo cáo. Dashboard
   không tự chạy `scalp-forward-report`; phần forward chỉ thay đổi khi có báo
   cáo được backend lưu. Hết cửa sổ không đồng nghĩa đã đạt kiểm chứng.
4. P6: quản lý trial và tùy chọn `ADAPTIVE_GOVERNANCE_ENABLED=true` theo
   [P6](P6_ADAPTIVE_GOVERNANCE.md). Không bật opt-in chỉ bằng việc mở trang.
5. Trên browser hỗ trợ PWA, chọn cài đặt từ menu browser hoặc nút “Cài ứng dụng”
   khi browser cung cấp install prompt. Windows dùng browser hỗ trợ PWA;
   điện thoại truy cập backend qua HTTPS. HTTP localhost dùng để thử trên máy
   chạy backend; HTTP qua IP LAN không đủ điều kiện service worker trên đa số
   browser. Cấu hình TLS và quyền truy cập thuộc môi trường triển khai.
6. Ngắt mạng: nhãn chuyển offline, không có giá/API được lấy từ service worker.
   Đóng/mở lại online để nhận shell mới sau khi service worker cập nhật.

## Chưa làm / không suy diễn từ bản này

- Chưa đóng gói APK hoặc EXE native, chưa kiểm thử cài đặt trên điện thoại thật.
  PWA là bước đầu theo roadmap P7; chưa cần vận hành một engine thứ hai.
- Không có benchmark latency trên VPS/DB của người dùng hoặc lợi nhuận live.
  Event→commit là thống kê paper; không phải độ trễ đặt lệnh/khớp của sàn.
- P5 nghiên cứu bộ lọc trên cơ hội baseline có sẵn, không chứng minh tạo ra
  toàn bộ cơ hội breakout/sweep/order-flow độc lập. Cần paper forward đủ thời
  gian/mẫu, đánh giá walk-forward, spread/slippage thực tế trước quyết định mới.
- P6 thêm guard calibration theo regime, không fit calibrator riêng cho từng
  regime và không đảm bảo mô hình tốt hơn mỗi ngày. Candidate thiếu bằng chứng
  bị giữ lại; không hạ ngưỡng để ép promotion.
- Dashboard không biến server local thành dịch vụ Internet có authentication.
  Chỉ triển khai trong môi trường có kiểm soát truy cập phù hợp với app hiện có.

## Kiểm thử

`python -m pytest tests/test_p7_research.py tests/test_training_dashboard_web.py -q`

`node --test tests/test_research_ui.js`

Các test kiểm tra GET chỉ đọc, DB rỗng không bị migrate, scope và dữ liệu ẩn,
cache snapshot, freshness khi heartbeat mới nhưng quote cũ, không cache API,
hủy request, phản hồi đảo thứ tự và render bằng text node.

Kết quả local khi hoàn tất P7: suite Python tổng có 820 passed và 74 subtests
passed; một test service SIGKILL không chạy qua vì môi trường không cung cấp
`/proc/<child-pid>/stat`. Sau đó bổ sung test registry sai DB/scope: toàn bộ 10
test P7 + dashboard routes đều passed. 14 test JavaScript passed, compile Python
và syntax JavaScript passed. Không sửa/skip test SIGKILL để che lỗi; dùng CI Linux
để kiểm chứng môi trường service thật. Visual smoke bằng Chromium chưa thực hiện
được trong runtime này: không có binary và tải browser thất bại. Cần kiểm tra
hiển thị/cài đặt trên browser và thiết bị thực; test DOM/service-worker không
thay thế kiểm tra đó.

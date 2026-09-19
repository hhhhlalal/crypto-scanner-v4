# Cắt gọn sau Alpha.21.6 và phạm vi Alpha.21.7

Baseline: main `73b60998af58ed962461f23e563ce55c19fb470d` (PR #24).
Đánh giá source và dữ liệu tổng hợp; không đo trên DB vận hành, không suy ra lợi nhuận.

## Phần có thể cắt ngay, giữ chức năng

| Phần | Bằng chứng | Xử lý trong 2.1 | Hiệu quả thực tế |
|---|---|---|---|
| Session lab trùng root/package | CLI và test import `learning.session_breakout_lab`; root có 413 dòng nhưng chưa được CLI dùng | Hợp nhất vào package; root còn 10 dòng re-export để giữ import cũ | Giảm một implementation phải bảo trì; không tự giảm CPU scanner |
| Hai mẫu `.env.example` / `env.example` | Chung 406 dòng đầu, phần sau lệch health và lab | Giữ toàn bộ biến trong `.env.example`, bỏ `env.example` | Tránh chỉnh nhầm; không đổi `.env` hiện có |
| Quét lại lịch sử trong rolling macro | Mỗi endpoint duyệt tất cả pairs để tìm cửa sổ | Tiến con trỏ trái, lấy cùng đoạn và cùng NumPy reduction | O(n²) lọc thành O(n), tổng gồm correlation O(n·w); xem benchmark |
| Cache session history giữ sau run | `_history` tồn tại theo tuổi thọ object, không có eviction | Dọn trước/sau mỗi lần run, cả exception | Không giữ các khoảng bar cũ giữa nhiều lần gọi; chưa định lượng RAM production |
| CLI macro có universe riêng | `--symbols` mặc định hardcode 5 coin lấn cấu hình | Không truyền coin khi thiếu option; class đọc config | Một nguồn cấu hình, mặc định không đổi |

## Phần nên hoãn cắt

| Phần | Lý do giữ | Điều kiện để xử lý tiếp |
|---|---|---|
| ORB/Fibonacci/macro và các lab khác | Chưa có kết luận bác bỏ; session/macro không được tự gọi trong scan loop | Đo runtime và bằng chứng ngoài mẫu; áp lifecycle sau Phase 2 |
| LivePriceService / market observatory / intrabar paper | Dùng cho giá live, biểu đồ, lưu bar và cập nhật paper; các vai trò không tương đương | Profile request/CPU/DB theo tác vụ rồi mới gộp luồng dữ liệu |
| Learning maintenance / model governance | Có lịch, cổng bằng chứng và rollback | Đo chi phí; không bỏ safety gate để làm nhanh |
| Hai governance implementations | Có khác biệt policy/model và cổng dữ liệu | Theo Phase 3 đã thống nhất: policy trước, model sau, PR riêng |
| Tách config.py | Tách file giúp tổ chức, không tự giảm CPU/RAM | Sau Phase 2 merge và test xanh; giữ re-export |
| Các lệnh status cũ | Có thể được script/dashboard sử dụng | Giữ API; overview tái dùng hàm status ở mục 2.2 |
| Changelog và file diff lịch sử | Là tài liệu; xóa gần như không giảm runtime | Phục hồi/bảo toàn nội dung rồi tổ chức ở Phase 3; không xóa trong PR này |
| NumPy/pandas/LightGBM/CCXT | Có đường dùng thật trong engine/training/collector | Chỉ bỏ dependency sau khi xác định không còn caller; chưa có bằng chứng |

## Bảo toàn nghiên cứu khi nối config

Trước đây CLI vẫn chạy package hardcode. Alpha.21.7 nối config thật và lưu snapshot
trước khi claim selection; cả bootstrap, band Fibonacci và regime config được đóng
băng. Cost/policy/plan đã lưu tiếp tục được dùng. Khóa experiment giữ nguyên, không
hash config vào khóa để tạo cơ hội thử lại cùng holdout. Macro run ID có config vì
macro là phép đo mô tả, không phải cổng one-shot.

Kết quả holdout hoàn tất từ bản cũ trả lại nguyên vẹn. Selection cũ dở thiếu snapshot
không đủ thông tin để tái dựng chắc chắn điều kiện lúc chọn, nên không tự replay;
report báo blocked, giữ state để điều tra. Không xóa state để thử candidate khác.
Thay đổi nội dung bars/vintages sau crash vẫn là giới hạn của replay lịch sử hiện có;
snapshot cấu hình không phải snapshot toàn bộ dataset. Không tuyên bố đã giải quyết
toàn bộ tính tái lập dữ liệu trong PR này.

## Đo rolling offline

Dữ liệu tổng hợp business days, prices sin/cos cộng drift, window 30/90 ngày;
Python 3.12, NumPy 2.2.6; median 5 lần sau một lượt đối chiếu output. Baseline là
`MacroCorrelation.rolling` tại main trên, cùng máy và dữ liệu. Không tải mạng.

| Phiên | Cửa sổ | Cũ (ms) | Mới (ms) | Tỷ lệ cũ/mới |
|---:|---:|---:|---:|---:|
| 520 | 30 | 34.382 | 23.441 | 1.47x |
| 520 | 90 | 35.743 | 26.408 | 1.35x |
| 2000 | 30 | 240.930 | 95.986 | 2.51x |
| 2000 | 90 | 248.888 | 110.477 | 2.25x |

Output bằng nhau chính xác cho cả bốn trường hợp. Test regression còn đối chiếu dữ
liệu thiếu phiên/close âm. Không dùng cumulative moments, tránh drift số học ở cửa
sổ có variance nhỏ. Không suy rộng tỷ lệ này thành tăng tốc toàn bot: macro không
nằm trên đường scan chính. Mục tiêu đã kiểm chứng là ít trùng code và rolling nhẹ
hơn; cần profile vận hành riêng để nói về CPU/RAM hoặc latency end-to-end.

## Bước tiếp theo

1. Review/test 2.1 trên môi trường vận hành với config mặc định trước.
2. Hoàn thiện `overview` ở 2.2, giữ các status cũ; đo số truy vấn và latency trước
   khi đưa overview vào dashboard polling.
3. Chỉ sau Phase 2 merge và test xanh mới làm governance/config-package/lifecycle.

# Review commit 1e32524 — trước khi tiếp tục Phase 1.3

Baseline: `1e32524a32f1a0bf20aa55f48388e1b5a136fe21`, so với
`f521604ce0cacecf379ad9eb00e1df1c0765c108`. Review source và test, không
đọc DB vận hành để suy ra lợi nhuận, không train hay mở holdout.

## Kết luận

Các thay đổi đi đúng hướng về tách logic quyết định khỏi I/O, cấu hình tập
trung và tái dùng status. Tuy nhiên, chưa đủ điều kiện coi Phase 1/2 hoàn
thành: kiểm thử baseline có 429 pass, 2 fail; một phần code mới chưa được
đường chạy thực tế sử dụng. CI upstream đỏ trên cả ba matrix; log Ubuntu
3.10 và test cục bộ cùng chỉ ra lỗi newline của VERSION.txt.

## Phát hiện và cách xử lý

| Mức | Phát hiện trong commit được review | Tác động / đề xuất |
|---|---|---|
| P1 | `main.py` bỏ qua boolean của `send_report`; `send_setup_updates`/`send_paper_updates` trả số lượng và thường nuốt lỗi HTTP bên trong. Không có exception vẫn đặt `notify_ok=True`. | Cảnh báo kênh gửi có thể không bao giờ kích hoạt. Theo dõi batch payload thật; no-op không là success; batch lỗi một phần vẫn là lỗi. Sửa trong phần tiếp nối 1.3. |
| P1 | Heartbeat chỉ được xét sau khi `run_cycle` và notification kết thúc; `_apply_health_decision` được await trực tiếp ngoài khối bảo vệ vòng quét. | Scan chờ I/O thì heartbeat cũng chờ; lỗi health có thể kết thúc vòng chính. Chuyển poll sang task độc lập, timeout và dọn task khi shutdown. Sửa 1.3. |
| P1 | Collector bắt CCXT exception và tái dùng cache/None nhưng health chỉ biết exception thoát khỏi vòng chính. | Không phát hiện 429 kéo dài; scan 0 symbol vẫn bị coi thành công. Quan sát lỗi trước fallback, giữ nguyên fallback/limiter, đếm scan 0 symbol là lỗi vận hành. Sửa 1.3. |
| P1 | Heartbeat ghi “bình thường” ngay cả khi lỗi vẫn tiếp diễn trong cooldown. | Gây hiểu nhầm về tình trạng hoạt động; thông báo DEGRADED cùng ngữ cảnh. Sửa 1.3. |
| P1 | Bản cấu hình hóa `session_breakout_lab.py` nằm ở root; CLI và test import `learning.session_breakout_lab`. | Config mới chưa có hiệu lực cho ORB/Fibonacci. Mục 2.1 cần chuyển đúng implementation vào package, một nguồn duy nhất và test integration bằng config khác mặc định. Chưa sửa trong PR 1.3. |
| P1 trước khi kích hoạt bản lab root | Bản lab mới lưu selected candidate, cost, baseline, holdout plans nhưng không đóng băng config bootstrap/gates; `_finish` đọc `self.config` hiện tại. | Resume sau crash có thể dùng điều kiện nghiên cứu khác. Lưu config cùng selection rồi dùng snapshot khi resume; không tạo experiment key mới chỉ vì đổi config để mở lại cùng holdout. Giữ purge và one-shot gate. |
| P2 | `VERSION.txt` thiếu newline, trong khi hai CLI in newline. | Hai test fail. Khôi phục newline; không nới assertion. APP_VERSION tiếp tục đọc VERSION.txt. |
| P2 | `env.example` mới khác với `.env.example` đang được README hướng dẫn sao chép. | Người vận hành dễ bỏ sót cấu hình. Hợp nhất về `.env.example` khi xử lý 2.1; 1.3 thêm đúng health keys vào file chuẩn. |
| P2 | Thêm 12 khối vào `status`, chưa có lệnh `overview` dạng bảng và timestamp. | Chưa đạt giao diện yêu cầu 2.2, output JSON lớn hơn, nhiều truy vấn hơn. Giữ status cũ tương thích; thêm overview dùng lại status functions, thử trên DB lớn trước khi gắn dashboard polling. |
| P2 | Các changelog V3/V4, architecture audit và QUICKSTART bị xóa khỏi root nhưng không có bản tương ứng trong `docs/changelog/`/`V3_HISTORY.md`. README còn link cũ. | Đây là xóa tài liệu, chưa phải di chuyển bảo toàn nội dung. Phục hồi từ Git rồi tổ chức lại trong PR tài liệu riêng; chưa tiếp tục refactor Phase 3. |

## Thuật toán và hiệu năng

- Macro vẫn ghép return trên cùng cặp ngày giao dịch, không nội suy cuối
  tuần; query vintage vẫn giới hạn `observed_at_ms <= cutoff`. Patch không
  đưa correlation vào signal/score. Đây là đo lường, chưa chứng minh alpha.
- Đổi hằng số sang config không tự làm phép tính nhanh hơn. `rolling()` vẫn
  duyệt toàn bộ cặp cho từng endpoint: O(n²) mỗi coin/asset/window. Với mặc
  định 5 coin, 3 asset, 2 window, lookback 740 ngày, phạm vi còn hữu hạn.
  Nên đo runtime trên DB thật trước khi tăng lookback; nếu cần tối ưu dùng
  cửa sổ trượt, kèm test tương đương số học và giữ ranh giới ngày.
- Macro constructor chưa validate config được inject. Bổ sung validate;
  chặn min-pairs lớn hơn window và không âm thầm dùng ngưỡng dài cho window
  ngoài cấu hình. Lưu config thực dùng trong report để giải thích kết quả.
- ORB/Fibonacci trong package đang chạy giữ logic cũ: nến đóng, DST theo
  phiên, pivot đã xác nhận, split theo thời gian và purge. Bản root giữ các
  cơ chế này nhưng cần giải quyết snapshot config trước khi nối production
  research path. Không thay seed để tìm kết quả đẹp.
- Unit test config mới chỉ chứng minh validator, không chứng minh CLI dùng
  config đó. Thêm test chạy chính đường import CLI với cấu hình khác mặc định,
  và test resume holdout sau thay đổi config.
- Health dùng monotonic, trạng thái nhỏ trong RAM, không thêm truy vấn DB
  hoặc request sàn. Chỉ thêm notification qua kênh đã opt-in.

## Thứ tự tiếp tục

1. Sửa chuẩn file version và hoàn thiện health 1.3 trên code mới của người dùng.
2. Review/merge và xác nhận vận hành; sau đó sửa 2.1, rồi hoàn thiện 2.2,
   mỗi mục một PR. Không gộp sửa lab/CLI vào health.
3. Chỉ tiếp tục governance/config-package/lifecycle Phase 3 khi Phase 1/2
   đã hoàn thành và test xanh; bảo toàn nội dung tài liệu đã bị xóa.

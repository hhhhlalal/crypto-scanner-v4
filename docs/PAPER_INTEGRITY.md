# PAPER · Chất lượng dữ liệu và đối chứng WAVE

Phiên bản alpha.33 giữ nguyên cấu hình thoát do người vận hành chọn. Khi bật MIN_NET_RR, vùng WAVE phải đáp ứng tỷ lệ lời/lỗ ròng sau phần chốt sớm theo cấu hình. Khối lượng thực tế có thể được làm tròn khi cấp vốn. Số setup mới có thể giảm. Lệnh đang mở giữ thông số đã lưu.

## Kiểm tra sau triển khai

Chạy bằng tài khoản dịch vụ với tệp môi trường và thư mục dữ liệu của dịch vụ. Lệnh account đọc SQLite một lần, không đồng bộ vòng đời, không tạo cơ sở dữ liệu và không gọi sàn. Trường ledger.ok đối chiếu số dư đã chốt. Dùng nhật ký để xem equity đang biến động.

```sh
python ops/service.py status
python ops/service.py account
```

Kiểm tra WAVE_DIRECTION_SHADOW và phase_ms trong nhật ký. Các bộ đếm hướng dừng trước kiểm tra vùng và khối lượng. Không dùng chúng làm lợi nhuận giả định. Trong wave_context_json, grade_experiment_v1 và direction_shadow chỉ dùng thông tin tại đăng ký. fill_audit_execution_json.wave_quote là ảnh chụp sau xác nhận, có thể đến muộn. Không coi đó là giá có thể giao dịch tại thời điểm đóng nến.

## Hai phép so sánh trên cùng tín hiệu

Dùng bản sao SQLite ngoài vòng quét với đúng chính sách và cấu hình chi phí của lần thu thập. Không chạy thống kê nặng trên máy đang thu giá.

```sh
python -m learning.wave_lab data/learning.db --strategy volume-first-retest-v2 --policy confirmed-partial-v1 --variants E0 skip_b skip_b_transition
```

E0 dùng chính sách đã lưu. skip_b chỉ nhận A. skip_b_transition chỉ loại hạng B khi market_regime là TRANSITION. Thiếu dữ liệu bắt buộc thì loại khỏi cả hai vế tương ứng. Mỗi phép so sánh dùng sổ mô phỏng 100 USDT được hoàn tác độc lập trên bản sao. Các bộ đếm trong account chỉ gồm setup mới đăng ký, chưa phải vị thế hoặc PnL. Xem coverage, parity, blockers và số cặp trước khi so sổ. Không tự thay đổi chiến lược sau khi xem kết quả.

## Tương thích dữ liệu

Scanner thêm hai cột có thể trống vào signal_samples khi khởi tạo. Mẫu WAVE mới lưu cấu hình vòng đời và giờ quyết định. Mẫu khác phiên bản mà thiếu cấu hình bị cách ly, trừ dữ liệu được đánh dấu legacy-touch-v1. Các fill nghiên cứu cần xác nhận nhưng thiếu mốc khớp xác nhận bị loại ở đường đọc load_plan_outcomes. Không xóa lịch sử hoặc ghi lại sổ tiền. Nhãn cũ chưa có đủ bằng chứng đồng hồ vẫn cần được đánh giá riêng.

Huấn luyện xác suất dùng trọng số không phụ thuộc độ lớn kết quả. Xác minh lại các mô hình cũ trước khi so sánh với lần huấn luyện mới. Không hạ yêu cầu dữ liệu hoặc giới hạn rủi ro khi chưa đủ mẫu.

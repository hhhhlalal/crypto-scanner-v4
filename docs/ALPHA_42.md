# Alpha.42 · Hướng giá và cơ hội WAVE

Dùng cùng khoảng quyết định UTC, ảnh chụp và nhật ký đã kiểm tra theo [Alpha.41](ALPHA_41.md). Lệnh ML ngoại tuyến trong [hướng dẫn PAPER](ALPHA_38_40.md) trả thêm các trường sau.

- `direction.target = price_up_12h` dự báo giá đóng cửa sau 12 giờ cao hơn giá lúc phát tín hiệu. Nhãn chỉ được dùng trong tập huấn luyện khi đã biết trước mốc chia.
- `r6.labels_by_side` tách LONG và SHORT. Tỷ lệ tăng và đúng hướng lấy mẫu số `priced`. Giá đứng yên không được tính là đúng hướng. So sánh mức thay đổi có dấu với trung bình nhóm NEUTRAL đã chọn cùng lúc, cùng loại tài sản và nhóm ATR. Mẫu số `matched` chỉ gồm nhóm có đủ giá sau 12 giờ. Thiếu mẫu trả về null. Các mức thay đổi tính bằng điểm cơ bản, chưa tính chi phí.
- `wave_funnel.by_side` đếm các lần thử theo quyết định, kể cả trùng và bị chặn. `outcomes` đếm riêng từng mã đăng ký một lần, cấp vốn nếu ít nhất một tài khoản nhận vị thế. Thiếu bản ghi phân bổ khác với bị từ chối vốn. Khi giới hạn kỳ, chỉ quy kết chuyển trạng thái nếu đã biết nhãn cuối trước khi kết thúc kỳ. Dữ liệu cũ thiếu giờ biết từng bước nằm trong nhóm chờ hoặc chưa rõ.

Ảnh chụp nghiên cứu dùng tối đa 36 nến 15 phút liên tiếp đã đóng. Ưu tiên giờ nhận từng nến, sau đó giờ nhận cả khung. Khi dữ liệu lịch sử không có cả hai, chỉ kiểm được giờ đóng. Pivot cần hai nến xác nhận bên phải. Các mức đã lưu từ phiên bản trước giữ nguyên. Thay đổi này không tự áp dụng mô hình hay sửa điều kiện vào lệnh của A.

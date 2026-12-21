# Alpha.44C · Cạnh tranh vốn và stress

Hàm `learning.paper_lab.probe.probe` chạy ngoại tuyến trên một ảnh chụp, một nhật ký và cùng khoảng UTC cho cả hai kịch bản. Tập khóa cơ hội và trạng thái đăng ký phải giống nhau. Dùng [44B](ALPHA_44B.md) cho cách ghép cặp. Trên mỗi sổ stress, cộng 1 bps phí và 2 bps trượt giá mỗi chiều, trễ một nến và giảm một nửa độ sâu. Sổ gốc và dữ liệu nguồn không bị ghi lại.

## Đọc chênh lệch cấp vốn

- `same_fill` đếm cùng cơ hội khớp ở cùng giá và thời điểm. Xét tiếp khi lượng được cấp khác nhau, kể cả một bên không được cấp.
- `competing_capital` cần danh mục đang mở khác nhau ngay trước lúc xét và một giới hạn ràng buộc trên sổ có vị thế mở (rủi ro, tương quan, ký quỹ hoặc stress). `occupied_symbol` tách trường hợp đã có vị thế cùng mã. Đây là bằng chứng cơ chế, chưa cô lập được tác động nhân quả của từng vị thế.
- `allocation_unattributed` giữ riêng phần còn lại, kể cả khác số dư hoặc thiếu đầu vào. Không gán việc từ chối trực tiếp bởi K2, T1 hoặc giá khớp khác nhau cho cạnh tranh vốn. Các nhóm này giải thích một phần của thay đổi cấp vốn, không cộng thêm vào tổng.
- Chỉ giữ trong bộ nhớ trạng thái đã có hiệu lực tại lúc xét. Tệp xuất chỉ có số đếm theo ngày quyết định UTC và mã lỗi. Đối soát A với dữ liệu gốc ở kịch bản cơ sở. Kiểm tra tính toàn vẹn và funding ở cả hai kịch bản.

Chạy `python -m pytest -q tests/test_alpha44c.py` để kiểm tra hai mã tranh vốn, đảo thứ tự đầu vào, chứng cứ thiếu, tập cơ hội và dữ liệu xuất. Giới hạn 0,4% trong ca thử chỉ dùng để tạo tình huống tranh vốn trên sổ tạm.

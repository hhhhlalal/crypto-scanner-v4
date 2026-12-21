# Alpha.41–46 · Kế hoạch PAPER đã chốt

Ngày 21/12/2026 · Mốc đối chiếu [769a4f2](https://github.com/hhhhlalal/crypto-scanner-v4/commit/769a4f2a5493183546ae2146ecd3ff2ec57fc0b9) · Tiếp nối [Alpha.38–40](ALPHA_38_40.md)

Chốt thứ tự, giới hạn và điều kiện nghiệm thu. Đây là kế hoạch công việc. Giao thức xác nhận v2 chưa được duyệt và chưa mở kỳ. Mỗi bước phải có bằng chứng riêng. Thiếu bằng chứng thì giữ sổ PAPER chính A, ghi rõ nguyên nhân và chỉ báo cáo mô tả.

## Ràng buộc xuyên suốt

- Giữ một lần vào mỗi vị thế, một vị thế mỗi mã, không DCA, không gửi lệnh thật. Giữ cấu hình A, cờ router, xác nhận retest, R:R ròng tối thiểu 1,2 và vùng WAVE tối thiểu 0,10 ATR. Không bỏ kiểm tra vốn SCALP.
- Chuẩn đối chiếu A là 100 USDT, rủi ro mỗi lệnh tối đa 1%, ký quỹ mỗi lệnh tối đa 2,2%, tham gia độ sâu tối đa 1%, giữ giới hạn tương quan và từ chối cấp vốn khi thiếu bằng chứng bắt buộc. Không tự sửa cấu hình VPS để đạt chuẩn.
- Giữ tắt tự thăng hạng và tự chạy quản trị hằng ngày. Bảo toàn tệp khóa và kết quả v1. Không đổi phiên bản phân tích giữa kỳ, không dùng lại dữ liệu đã xem cho xác nhận mới. Cô lập nghiên cứu nặng khỏi vòng quét.
- Mỗi thay đổi cần ca thử âm và dương bằng dữ liệu tạm, kiểm tra đối soát và CI. Tách kết quả kiểm thử phần mềm, nghiệm thu trên VPS và bằng chứng hiệu quả kinh tế.

## Alpha.41 · Độ tin cậy dữ liệu và kiểm soát kỳ

1. Ghi nhận commit, cấu hình, phiên bản dữ liệu, kỳ đang mở, số dư và funding chuyển tiếp. Sao lưu nhất quán cả cơ sở dữ liệu và nhật ký trước khi thay đổi. Kiểm tra phục hồi và đối soát trước ngưỡng dọn 35 ngày hoặc 512 MiB.
2. Dùng chung phạm vi WAVE cho sổ và ML trước khi chia tập theo thời gian. Lọc sàn, khung, chiến lược, chính sách và khoảng quyết định UTC `[start, end)`. Đếm từ toàn bộ đăng ký trong phạm vi. Tách chưa đến hạn, đã đến hạn thiếu nhãn, nến muộn và ca hợp lệ. Mẫu đến hạn thiếu bằng chứng vẫn nằm trong mẫu số độ phủ. Không cho dữ liệu đến sau mốc biết lọt vào tập học.
3. Tách giờ đóng nến, giờ nhận, giờ ghi, giờ quyết định và giờ biết nhãn. Gắn mã phiên, số thứ tự và mốc đầu/cuối cho nhật ký. Đếm cả vòng quét không có quyết định. Phát hiện lô trùng khác nội dung, khoảng trống, lỗi ghi cuối phiên, đầy đĩa, mất điện và khởi động lại. Lỗi ghi chỉ chặn đánh giá kỳ bị ảnh hưởng, không làm thay đổi A.
4. Đăng ký kỳ bền vững trước khi phát lại. Chỉ một tiến trình được tính cho cùng kỳ và ảnh chụp. Chặn tiến trình hết quyền ghi đè kết quả khi phục hồi. Lưu kết luận nguyên tử, tái xuất được sau sự cố. Không cho xem trước lợi nhuận chồng kỳ qua lệnh, API, dashboard, log hay tệp xuất. Giữ quyền xem sức khỏe vận hành, rủi ro và nợ funding.

**Nghiệm thu** bằng cách chèn dữ liệu khác sàn và khung tại cả mốc cũ lẫn mới. Phân chia tập, các lần huấn luyện và kết quả phải trùng bộ sạch. Thử nến đến muộn, nhãn thiếu, hai tiến trình tranh cùng kỳ, mất lô cuối, đầy đĩa và khôi phục từ bản sao. Ghi rõ giới hạn của dữ liệu lịch sử.

## Alpha.42–43 · Phát lại đúng thông tin và dòng tiền

| Bản | Phạm vi trong sổ nghiên cứu | Điều kiện đạt |
|---|---|---|
| 42 | Lọc nến có thể biết trước khi lấy 36 nến cuối, kiểm pivot và hướng. Tách nhãn giá tăng, hướng đúng và vượt đối chứng. Đo bỏ lỡ từ cơ hội đến chạm, xác nhận, khớp và cấp vốn. | Sửa phần tương lai không được đổi quyết định quá khứ. LONG và SHORT có kiểm thử riêng. |
| 43 | K9 và K9_0 chỉ dùng chuỗi nến đã nhận liên tục. Kiểm cả nến thoát sau hạn chờ vào. Thiếu chứng cứ thì giữ chỗ, ghi lý do. | Hai luồng có cùng thông tin tại thời điểm quyết định phải cho cùng hành động, lý do và trạng thái chỗ trống. |
| 43 | E0 và K3 tách dự phóng, lượng chốt thực sau làm tròn, stop có hiệu lực, gap và quyết toán. Đối soát chi phí, funding và vốn. Tách lý do SCALP thiếu dữ liệu, quy tắc sàn và giới hạn vốn. | Kiểm cả hai chiều, bước lượng làm phần chốt về 0, gap ở giá mở cửa tiếp theo, thiếu nhãn và cạnh tranh vốn. Không đếm gap hai lần hoặc lấy khoảng cách stop làm trần tác động. Không suy khớp SCALP từ râu nến. |

**Trước G0** chạy A/A PAPER tắt và bật bộ ghi trên cùng đầu vào, đo cả vòng quét theo nhóm tải trong 24–48 giờ ban đầu. Cần ít nhất 20 mẫu mỗi nhóm so sánh. Dừng tính năng mới nếu p95 tăng trên 10%, lệch quyết định, vị thế, dòng tiền hoặc mất lô. Thiếu mẫu thì tiếp tục đo. Khóa chương trình xuất chất lượng trước khi mở G0.

## Alpha.44 · G0 thăm dò có che kết quả

Đo 28 ngày đầu, kiểm chất lượng ngày 14, rà soát khả thi ngày 30, ngân sách tối đa 60 ngày. Tính riêng số cơ hội, thay đổi hành động, cấp vốn, thoát và khác biệt về sau do cạnh tranh vốn trên cùng cơ hội, theo ngày UTC. Đo cả cơ sở và stress. Không chọn ứng viên bằng PnL.

Ưu tiên chẩn đoán K2 do quy tắc chi phí 0,20R và bước giá rõ ràng. T1 chỉ loại TradFi đã nhận diện, báo riêng UNKNOWN. Không xếp hạng hai chính sách từ 6 lệnh. Bỏ ngưỡng cứng 15/20. Không đủ khác biệt hoặc không khả thi thì dừng ở mô tả.

## Alpha.45 · G1 thiết kế và G2 kiểm định ngoại tuyến

- Chọn tối đa một ứng viên vì lý do cơ chế. Khóa trước thời hạn tối đa, biên kinh tế Δ₀, hiệu ứng thiết kế Δ₁ > Δ₀, vốn, mô hình chi phí, phương án xử lý ngày thiếu, miền bắt buộc và miền thăm dò. Ghi mã băm thiết kế, dữ liệu và chương trình.
- Tính tiền ngày UTC từ quyết toán ròng sau phí, trượt giá và funding, trừ chi phí vận hành chung và tăng thêm đúng một lần. Giữ ngày không có hành động. Không cộng sẵn lợi ích vào ngày không có thay đổi. Chỉ phục hồi ngày thiếu từ bằng chứng có thời gian gốc. Không bỏ ngày hay ca bất lợi để chạy lại.
- Kiểm đồng thời kỳ vọng tiền ròng ứng viên dương và phần hơn A vượt Δ₀. K9 còn phải vượt K9_0. Kiểm sai số từng thành phần và quyết định chung. Độ lệch chuẩn bằng 0 trên dữ liệu thật cho kết quả chưa kết luận.
- Thử đuôi lỗ hiếm, thắng có nhiễu, phụ thuộc theo cụm, thay đổi chế độ, phương sai và không khác hành động. Với chuỗi +1/−19 có xác suất lỗ 5%, lô 7 ngày, 84 ngày và ngưỡng 2,987, mức bác sai là 5,947% khi độc lập và 12,251% nếu mỗi ngày có xác suất 60% sao chép ngày trước, còn lại lấy mẫu mới. Ở 175 ngày và ngưỡng 3,375, trường hợp phụ thuộc vẫn đạt 8,613%. Đây là ca hồi quy giả lập. Chưa duyệt các ngưỡng này hay công thức T_tail làm bảo đảm.
- Chỉ qua khi sai số trong miền bắt buộc được kiểm soát ở mức 5% với độ chính xác định trước và xác suất qua **toàn bộ** điều kiện tại Δ₁ đạt ít nhất 80% trong thời hạn. Dùng kiểm định độc lập với hiệu chuẩn. Không chuyển kịch bản trượt sang nhóm thăm dò. Thiếu chính xác, không khả thi hoặc hai thiết kế trượt trên cùng G0 thì dừng và ghi nhận. Chạy ngoài VPS quét khi hạn chế CPU.

## Alpha.46 · G3 xác nhận trên dữ liệu mới

Chỉ mở sau G2 đạt và khóa cấu hình, chương trình, kết quả hiệu chuẩn, mốc bắt đầu và kết thúc trước khi thu. Từng sổ liên quan ở cơ sở và stress phải có tối thiểu 200 vị thế được cấp vốn đã quyết toán và 30 ngày có quyết toán. Giữ drawdown tối đa 10%, CVaR95 tối đa 5%, đối soát đầy đủ. Không kéo dài kỳ sau khi xem kết quả.

Kết quả cao nhất là `manual_paper_review`. Không tự chuyển chính sách, thay quy mô vốn, triển khai mô hình mới hay giao dịch thật. Nếu có sai lệch, lưu dấu vết, dừng phần nghiên cứu liên quan và giữ A.

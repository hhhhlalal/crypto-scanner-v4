# Tối ưu điểm vào, dừng lỗ và chốt lời WAVE (P6–P11)

Công cụ chạy ngoại tuyến trên giao dịch giấy WAVE 15 phút. Khi đăng ký tín hiệu, scanner chỉ ghi thêm dữ liệu đã biết vào `wave_context_json.optimizer`. Bộ chọn phương án và hai sổ thử nghiệm chạy riêng bằng lệnh dưới đây. Chiến lược đang dùng và vị thế đang mở giữ nguyên. Công cụ không gửi lệnh, không đặt thêm vị thế để bình quân giá và không tự đưa phương án mới vào vận hành.

## Chạy trên Windows

Mở PowerShell ở thư mục dự án, kích hoạt môi trường Python đã cài các phụ thuộc rồi chạy lệnh đầu tiên. Tệp SQLite phải tồn tại. Lệnh mở nguồn ở chế độ chỉ đọc, sao chép sang thư mục tạm và chạy các bước cập nhật lược đồ trên bản sao. Cần đủ dung lượng cho bản sao.

```powershell
python -m learning.trade_optimizer data/learning.db --detail > wave-dev.json
```

Chọn từng thử nghiệm trên cùng một bản chụp dữ liệu. Giữ một lệnh cơ sở để đo tác động của mỗi thay đổi.

| Mục đích | Tham số bổ sung |
| --- | --- |
| Chờ giá quét qua đáy hoặc đỉnh rồi trở lại vùng vào | `--mode sweep` |
| Xác nhận bằng 5 phút rồi 1 phút | `--mode mtf` |
| Kết hợp hai điều kiện trên | `--mode mtf-sweep` |
| Thử thoát sớm khi nến đóng phá vùng và khối lượng tăng | `--early` |
| Khảo sát tối đa 36 tổ hợp cho mỗi tín hiệu | `--matrix` |
| Trừ chi phí vận hành theo USDT mỗi ngày | `--daily-cost-usdt 0.20` (số minh họa, mặc định 0) |
| Chỉ lấy đúng phiên bản trong dữ liệu | `--strategy volume-first-retest-v2 --policy confirmed-partial-v1` (ví dụ) |
| Cố định thời điểm chốt báo cáo | `--as-of-ms` kèm thời gian Unix theo mili giây |

Sau khi chốt bộ tham số, giữ nguyên bản chụp, tham số và thời gian `--as-of-ms`. Để mở 15% cuối có dữ liệu, thêm `--holdout --expect-split` kèm giá trị `split.sha256` của lượt phát triển. Xem [ví dụ PowerShell và cách đọc bằng chứng](ALPHA_34.md). Chỉ đánh giá một lần. Nếu dùng kết quả để chọn lại tham số, cần thu dữ liệu mới. Giữ tệp chi tiết trên máy cá nhân.

## Cách đọc kết quả

1. Kiểm tra `coverage`, `unavailable` và `unavailable_by_symbol` trước. Dữ liệu cũ thiếu ảnh chụp lúc quyết định sẽ có `missing_optimizer_snapshot`. Máy quét thu thêm thông tin này cho tín hiệu WAVE mới. Không dựng lại các vùng cũ bằng chỉ báo ngày hôm nay.
2. `training.ready` cho biết lượng dữ liệu tối thiểu đã đủ chưa. `decisions` đếm số lần chọn mỗi phương án, chờ thêm mẫu, bỏ qua vì chưa có bằng chứng hoặc dừng do rủi ro. `matrix` chỉ tóm tắt tập học. Mỗi dòng riêng cho trạng thái thị trường, chiều lệnh, vùng vào, SL và TP. Mã `0.structure.runner` dùng vùng gốc, dừng theo cấu trúc và bám xu hướng tới TP2.
3. So `paired.delta_r_per_setup`, `paired.bootstrap.ci95`, `paired.missed_gains_r` và `paired.avoided_loss_r`. Các tín hiệu hợp lệ nhưng không vào lệnh có kết quả 0R, kể cả thời gian chờ đủ mẫu. Tín hiệu không xác minh được bị loại khỏi cả hai vế. Đọc thêm `baseline_book` và `book` để biết số lệnh thật sự được cấp vốn mô phỏng, sụt giảm vốn, tổng rủi ro và kết quả sau chi phí. `paired.daily` chỉ dùng ngày UTC có đủ bằng chứng scanner hoạt động.
4. `excursions` phân nhóm theo LONG/SHORT, mã, chế độ và hạng tín hiệu. MAE là mức bất lợi lớn nhất khi giữ lệnh và MFE là mức thuận lợi lớn nhất. `post_stop.recovered` đếm lần về TP trước khi giá đi ngược thêm 0,5R kể từ giá thoát. `continued` đếm chiều ngược lại, `neither` chưa chạm mốc nào, `no_followup` cho biết thiếu nến sau thoát. Giá sau thoát chỉ phục vụ phân tích.
5. `--detail` thêm `paths` với phương án và dự báo trước khi xem các nến tương lai, thời điểm cuối cùng dùng để học, giá giới hạn, giá khớp, SL, TP, phí, kết quả và số vốn rủi ro. `funded_net_usdt` bằng `null` khi sổ vốn không cấp tiền cho lệnh. Xem `book.counts` để phân biệt thiếu thanh khoản, giới hạn tài khoản và trùng mã.

| Trạng thái | Ý nghĩa |
| --- | --- |
| `insufficient_data` | Chưa đủ bằng chứng hoặc chưa có lệnh khớp trong phần đánh giá. |
| `unverified` | Có lỗi đối soát, sai khác với E0 hoặc thiếu giá đánh dấu. Xem `integrity_blocks` và `parity.discrepancies`. |
| `paused` | Bộ giám sát đã dừng đề xuất mới. Xem `guard.trip`. |
| `shadow` | Đã có kết quả mô phỏng. Đây chưa phải bằng chứng có lãi hay giấy phép chạy tiền thật. |

## Quy tắc mô phỏng

**P6 · Điểm vào.** Vùng 0 là vùng đã đăng ký. Tối đa hai vùng còn lại lấy từ các cụm giá 1h và 4h đã đóng, loại vùng chồng nhau. Đỉnh và đáy 15 phút cần hai nến xác nhận phía bên phải. Mặc định `retest` cần nến 15 phút đóng đúng chiều và lấy lại tâm vùng. Với `mtf`, ghép đúng năm nến 1 phút liên tục, đợi nến 1 phút kế tiếp đóng vượt đỉnh hoặc đáy cụm 5 phút và thử khớp ở giá mở cửa tiếp theo. Thiếu chuỗi phút thì báo `missing_1m_tape`. Không nội suy từ 15 phút.

Chỉ thử khớp một lần trong vùng, làm tròn theo bước giá theo hướng bất lợi. Kiểm tra lúc lập phương án và khi khớp. Mặc định yêu cầu tỷ lệ lợi nhuận/rủi ro ròng ít nhất 1,5, chi phí tối đa 0,10R, SL cách ít nhất 1,2 ATR. 1R là khoảng cách từ giá vào tới SL ban đầu. Mô hình tính phí hai chiều, trượt giá theo chênh lệch mua bán và funding dự kiến. Không dùng khoản funding có thể nhận để vượt điều kiện. `measured_funding` đếm số lần có dữ liệu quyết toán đủ theo mô hình hiện có. Phần còn lại dùng ước tính.

**P7 · Dừng lỗ.** So mức gốc trước khi dịch vì funding, đỉnh/đáy hoặc vùng khối lượng cao (HVN) ngoài vùng vào, và cực trị của nhịp quét. Hai cách sau dùng đệm lớn nhất trong 0,2 ATR, hai lần chênh lệch giá, hai bước giá và nhiễu lịch sử. Đệm học từ phân vị 75% mức xuyên qua vùng của ít nhất 20 lệnh E0 có lãi cùng chiều và trạng thái. Làm tròn lên theo 0,05 ATR và giới hạn phần học ở 1 ATR. Dừng lỗ chỉ có thể siết sau khi vào. Lựa chọn `--early` dùng khối lượng nến làm chỉ dấu thay thế và thoát vào giá mở cửa sau tín hiệu phá vùng.

**P8 · Chốt lời.** Các phương án mới đều đóng toàn bộ. `near` đặt mục tiêu trước HVN đối diện một bước giá. `fixed` đặt TP cách tâm vùng 2R theo kế hoạch. `structure` dùng TP1 và đợi đáy sau cao hơn hoặc đỉnh sau thấp hơn đã xác nhận để bảo vệ hòa vốn sau phí dự kiến. `runner` theo TP2, siết stop cách cực trị 2 ATR sau khi đi thuận 1,2R. Khi mở cửa xuyên SL, tính theo giá mở cửa. Nếu TP đã khớp ngay lúc mở cửa thì ghi nhận TP. Nếu chỉ biết cả TP và SL cùng nằm trong nến, ưu tiên SL. `barriers` đếm chạm 0,8 / 1 / 1,5 / 2 / 3R trước SL gốc trên toàn thời hạn. `censored` đếm trường hợp chưa phân định và vẫn nằm trong mẫu số. Đây là chẩn đoán độc lập với việc thoát sớm.

**P9 · Lựa chọn theo thị trường.** Tách cùng xu hướng, phá vỡ, đi ngang, ngược xu hướng, biến động cao và hỗn hợp. Ngược xu hướng cần SL sau nhịp quét. Thị trường đi ngang chỉ dùng `near` hoặc `structure`. Biến động cao cần SL theo cấu trúc hoặc nhịp quét. Mặc định tối đa ba phương án theo nhóm. Ước lượng lợi nhuận ròng mỗi tín hiệu từ xác suất khớp nhân với R ròng trung bình khi khớp. Tính hai điểm cho mỗi phương án, gồm R ròng mỗi cơ hội và chênh lệch so với E0 trên cùng cơ hội. Cả hai phải dương sau khi trừ 1,96 lần sai số chuẩn tính theo cụm ngày UTC. Xếp hạng theo chênh lệch sau phạt rồi mới xét kết quả độc lập. Xem `paired_vs_e0` trong ma trận. Đây là cách xếp hạng thận trọng, không hiệu chỉnh toàn bộ thiên lệch do thử nhiều phương án.

**P10 · Kiểm định.** Mặc định cần 300 kết quả E0, 200 lệnh khớp và 30 ngày UTC có dữ liệu theo cấu hình học kinh tế. Mỗi phương án trong nhóm cần 40 tín hiệu, 20 lần khớp và 5 ngày. Chọn đúng một phương án trước khi phát lại hoặc đứng ngoài. Chỉ học khi toàn bộ thời hạn đã kết thúc, đã qua thời gian chờ đóng nến, nến và funding đã được lưu và nhãn đã sẵn sàng trước quyết định tiếp theo. Giữ riêng 15% mốc quyết định cuối, loại mẫu vắt qua ranh giới và đóng băng ước lượng khi kiểm định. Hai sổ khởi tạo độc lập với 100 USDT, giữ kiểm tra quy tắc sàn, độ sâu, tương quan, giới hạn tổng rủi ro và tối đa 1% vốn dự kiến cho một lệnh. Giá nhảy qua SL có thể làm lỗ thực tế vượt dự kiến.

**P11 · Giám sát.** Bằng chứng đồng hồ, nến, sổ vốn và cấu hình tại thời điểm ra quyết định phải hợp lệ. Tín hiệu bị chặn không dạy bộ chọn. Trong mỗi lần phát lại, dừng đề xuất mới sau 5 lệnh khớp thua liên tiếp, hoặc khi 50 phương án đã chọn gần nhất kém E0 ít nhất 0,15R mỗi tín hiệu, hoặc tổng R ròng không dương với ít nhất 20 lệnh khớp trong cửa sổ đó. Bộ giám sát chỉ nhìn kết quả đã đủ thời hạn, kể cả trong phần kiểm định. E0 tiếp tục được tính. Trạng thái dừng được dựng lại từ lịch sử mỗi lần chạy và không tự mở lại giữa chừng.

Phạm vi chỉ gồm tín hiệu đã được scanner ghi nhận. Sổ thử nghiệm dùng chênh lệch giá và độ sâu tại thời điểm quyết định. Phát lại nến không tái hiện hàng chờ lệnh, độ trễ thực hay toàn bộ sổ lệnh tại thời điểm khớp. Trước khi cân nhắc thay đổi chính sách, cần đánh giá trên dữ liệu độc lập, gồm cả ngày xấu, lệnh bị bỏ lỡ, chi phí vận hành và mức sụt giảm vốn.

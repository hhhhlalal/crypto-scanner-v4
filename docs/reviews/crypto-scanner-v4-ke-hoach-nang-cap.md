# Crypto Scanner V4 — đánh giá và kế hoạch kiểm chứng khả năng sinh lời

**Bản giao việc cho agent kỹ thuật · 12/12/2026 · Tiếng Việt**

[Kho mã nguồn](https://github.com/hhhhlalal/crypto-scanner-v4) · [Mốc kiểm tra trên main](https://github.com/hhhhlalal/crypto-scanner-v4/tree/5f9b8ce60f4069422606d68a7df2729fbf3365ed) · `5f9b8ce60f4069422606d68a7df2729fbf3365ed`

> **Quyết định hiện tại — tiếp tục nghiên cứu và giao dịch mô phỏng. Chưa đủ cơ sở dùng vốn thật.** Ưu tiên sửa cách xác định lãi lỗ của danh mục có giới hạn vốn. Giữ hệ thống thu thập dữ liệu và quản trị rủi ro. Sau khi phép đo đáng tin, cho từng chiến lược cạnh tranh với phương án giữ tiền và với phiên bản đơn giản hơn trên cùng một tập cơ hội.

**Chủ dự án** có thể xem mục 2–4 và 6–7. Agent triển khai theo mục 1, 5, 8, 9 và phụ lục. Có thể tìm thẳng mã việc như `P0.2` hoặc mã ca thử như `C8`.

## 1. Lệnh giao việc cho agent

Đọc [AGENTS.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/AGENTS.md), đối chiếu SHA hiện tại, kiểm tra mã và test trước khi sửa. Có thể dùng nguyên văn đoạn sau làm yêu cầu khởi động.

> Hãy thực hiện **đợt A** trong mục 5 trên nhánh làm việc riêng. Đối chiếu C1–C8 ở phụ lục với HEAD và ghi những lỗi đã được sửa từ trước. Viết test hồi quy thất bại trước khi sửa. Bắt đầu với P0.1 và P0.2 để chặn kết luận sai. Chuyển lần lượt sang các đợt kế tiếp theo điều kiện nghiệm thu. Mỗi thay đổi hành vi phải có phiên bản mới, đối chứng, cách quay lui và bằng chứng chạy test. Nếu thiếu dữ liệu, ghi rõ phần bị chặn và tiếp tục công việc độc lập còn lại. Không sửa kết quả lịch sử, không hạ tiêu chuẩn để có GO, không gửi lệnh hay dùng khóa và cơ sở dữ liệu thật. Báo cáo theo mẫu ở mục 9.

**Mục tiêu chính** là tăng số USDT ròng mỗi ngày trên cùng vốn ban đầu, cùng trần rủi ro, sau phí, chênh lệch giá, trượt giá, funding và chi phí vận hành. Đo riêng tác động của các cơ hội bị bỏ qua. Có thể chọn đứng ngoài. Chấp nhận kết luận dừng toàn bộ chiến lược nếu bằng chứng không đạt.

| Thứ tự | Kết quả cần bàn giao | Tiêu chí hoàn thành |
|---|---|---|
| A · Chặn kết luận sai | Bộ test C1–C5 và C8, tách thời gian, khóa thử nghiệm và thống nhất tiêu chí xét duyệt | Chặn kết luận đạt khi danh mục lỗ, thiếu dữ liệu, trùng kỳ đánh giá hoặc thiếu cửa sổ kiểm tra |
| B · Sổ giao dịch | Khớp lệnh khả thi, phí và funding theo sự kiện, đối soát vốn, C6–C7 | Từng đồng USDT và từng đơn vị hợp đồng đều truy ngược được tới sự kiện gốc |
| C · Đối chứng | Hai danh mục biệt lập, cùng dữ liệu, quy tắc chọn lệnh xác định trước, kiểm tra điều kiện bất lợi | Phân biệt được lãi nhờ tín hiệu, nhờ mức tiếp xúc thị trường hay sai lệch mô phỏng |
| D · Ra quyết định | Báo cáo ngoài mẫu đã khóa, kết quả theo dõi tiến về phía trước và danh sách giữ/tắt | Mỗi kết luận có phạm vi, điều kiện đảo ngược và mức bất định. Không tự triển khai tiền thật |

**Giữ các ràng buộc của dự án** bằng cách chỉ vào một lần mỗi vị thế, không DCA, không tăng đòn bẩy để bù kết quả kém. Dùng cơ sở dữ liệu tạm và dữ liệu công khai hoặc bản xuất đã loại bí mật. Không đụng dữ liệu vận hành, cấu hình tài khoản, khóa, lịch sử lệnh hay mô hình đang phục vụ. Huấn luyện, kiểm định và tính toán nặng chạy ngoài luồng xử lý báo giá. Giữ đường thoát khỏi vị thế khi khóa lệnh mới.

### Cách đọc bằng chứng

- **Tái hiện** là kết quả chạy trực tiếp hàm của repo với chuỗi giá và SQLite giả lập. Phụ lục có mã chạy lại. Các ví dụ được thiết kế để lộ sai lệch, chưa đo tần suất hay thiệt hại thật.
- **Đọc mã** là hành vi thấy ở phiên bản được dẫn. Cần xác nhận tần suất bằng dữ liệu vận hành và cấu hình thực tế.
- **Theo PR** là số liệu do tác giả repo công bố. Chưa tự tải lại toàn bộ lịch sử sàn để chạy độc lập.
- **Đề xuất** là thiết kế hoặc giả thuyết cần kiểm thử. Các tên trạng thái, cấu hình hay trường mới dưới đây chỉ là đề xuất trừ khi đã dẫn định nghĩa có sẵn.

## 2. Chấm điểm và quyết định đầu tư công sức

**42/100 điểm về mức sẵn sàng chứng minh lợi nhuận.** Đây là thang đánh giá kỹ thuật có trọng số do người rà soát lựa chọn. Điểm không biểu thị xác suất thắng, lợi nhuận kỳ vọng hay tỷ lệ vốn nên đem giao dịch.

| Phương diện | Điểm | Căn cứ và cách cải thiện |
|---|---:|---|
| Nguồn dữ liệu và dấu thời gian | 9/15 | Có thu thập, lưu trữ và phát lại. Cần xử lý khoảng trống funding, thời điểm có dữ liệu và hợp đồng hủy niêm yết |
| Tính độc lập của kiểm định | 5/15 | Có chia theo thời gian và loại mẫu chồng lấn. C2 cho thấy giá tương lai có thể đổi tham số. Một cửa sổ kiểm định trùng tập cuối |
| Khớp lệnh và sổ lãi lỗ | 7/20 | Có bid/ask, chi phí và mô phỏng vị thế. C3–C6 phát hiện rủi ro ở lệnh thoát, phí đang mở, khối lượng lẻ và funding |
| Kiểm soát rủi ro | 11/15 | Có giới hạn vốn, tương quan, thanh lý và ngắt lệnh. Cần đối soát trạng thái khi có vị thế mở, mất dữ liệu và nhiều lệnh dừng cùng lúc |
| Bằng chứng lợi nhuận ròng ngoài mẫu | 3/25 | Có kết quả âm được công bố và công cụ đo. Chưa có bằng chứng đủ mạnh cho một danh mục có thể thực thi sau chi phí |
| Vận hành và tái lập | 7/10 | Có kiểm thử, công cụ dòng lệnh và khóa thí nghiệm. Cấu hình từng thử nghiệm và hành vi giữa các đường chạy còn khác nhau |
| **Tổng** | **42/100** | **Có nền tảng đáng giữ. Ưu tiên tính đúng và khả năng kiểm chứng.** |

### Những gì repo từng đo được

| Nguồn | Kết quả do tác giả báo cáo | Cách dùng |
|---|---|---|
| [PR 81](https://github.com/hhhhlalal/crypto-scanner-v4/pull/81) · 59.805 mẫu, 20 hợp đồng USD-M | AUC trên tập cuối 0,495 với mô hình gốc và 0,491 sau khi thêm đặc trưng phái sinh. Trung bình ròng qua các cửa sổ lần lượt −0,14% trên 202 lệnh và −0,26% trên 323 lệnh. Cả hai đều 0/3 cửa sổ dương. Tập cuối có 21 và 0 lệnh | Tạm ngưng mở rộng mô hình dự đoán hướng. Chưa thể quy toàn bộ lỗ cho từng đặc trưng hay cho nhánh kết hợp ML với quy tắc |
| [PR 82](https://github.com/hhhhlalal/crypto-scanner-v4/pull/82) · 333 ngày ngoài mẫu, rổ cố định 20 mã | Momentum theo xu hướng riêng từng coin 20 ngày, mua và bán khống, Sharpe 1,16. Lợi suất trung bình quy năm +55%, sụt giảm tối đa khoảng 38%, cận dưới trung bình −0,03%/ngày. Bốn họ chiến lược đều `NO_GO` | Mức +55% là trung bình ngày nhân số ngày năm theo [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L165). Không dùng làm mức tăng tài khoản thực hay dự báo |
| [PR 83](https://github.com/hhhhlalal/crypto-scanner-v4/pull/83) · đã vào main | Bổ sung hai đường chạy thử momentum 20 ngày tiến về phía trước | Giữ làm mốc đối chứng. Tách phiên bản sau khi sửa cách định thời điểm khớp và dữ liệu thiếu |
| [PR 85](https://github.com/hhhhlalal/crypto-scanner-v4/pull/85) · đã vào main, [docs/TREND_RESEARCH.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/docs/TREND_RESEARCH.md#L45) | Donchian mua theo xu hướng có lọc BTC, Sharpe 0,72 trên rổ còn niêm yết so với 0,41 trên rổ chọn lại theo tháng từ 60 mã. Trên rổ sau, Sharpe còn 0,36 khi chi phí gấp đôi và 0,13 khi trễ một ngày. Carry có vùng đệm đạt 0,33, sụt giảm 53,9%, Sharpe còn 0,03 khi phí mô phỏng gấp đôi. Tất cả `NO_GO` | Kiểm tra độ nhạy với rổ coin, giá và thời điểm. Giao thức, cửa sổ và mô hình khác PR 82. Đánh giá riêng từng thử nghiệm và khóa đúng số biến thể đã thử |

Kết luận có thể bảo vệ hiện tại là **chưa chứng minh được lợi thế sau chi phí**. Chưa có sổ lệnh tài khoản, mức phí cá nhân, khoản nạp/rút, độ trễ thực và chi phí vận hành để xác định nguyên nhân lỗ thực tế. Việc sửa sai lệch có thể làm kết quả thấp hơn.

## 3. Giữ, tạm tắt và loại bỏ

| Thành phần | Quyết định ngay | Điều kiện thay đổi quyết định |
|---|---|---|
| Bộ thu dữ liệu, dấu thời gian, replay, giới hạn vốn, ngắt giao dịch, lịch sử thử nghiệm | **Giữ và kiểm thử chặt hơn** | Không bỏ để tăng số lệnh. Mọi thay đổi phải qua kiểm tra bảo toàn vốn và phục hồi |
| Thăng hạng mô hình tự động | **Đóng băng trong môi trường nghiên cứu**. Dùng `LEARNING_AUTO_PROMOTE=false` và `train --candidate-only` khi thực sự cần train trong môi trường biệt lập | Chỉ được chuyển sang đánh giá paper có phê duyệt sau cổng chung, kèm hash dữ liệu và phiên bản |
| Điểm ML hướng giá trong swing | **Chạy song song không tác động**. Giữ nguyên nhánh đang có làm đối chứng, thêm nhánh chỉ quy tắc | Giữ vai trò quyết định nếu cải thiện lãi ròng trên cùng ngân sách, vượt chi phí và không làm xấu rủi ro đuôi theo quy tắc đã khóa |
| Bộ lọc hợp lưu, FVG, VWAP, tín hiệu dòng lệnh, dữ liệu phái sinh, mô hình bổ sung | **Chưa xóa mã**. Đo từng nhóm bằng cách bỏ từng nhóm khỏi đối chứng | Gỡ khỏi đường quyết định nếu phiên bản đơn giản thắng có ý nghĩa. Nếu chưa đủ dữ liệu, tiếp tục ghi quan sát hoặc tạm lưu trữ |
| Scalp chốt một phần, dời dừng về điểm vào | **Chỉ đánh giá mô phỏng** đến khi qua C6–C7 | Mở lại cho thử nghiệm có vốn mô phỏng nếu khớp được, kỳ vọng sau phí dương và tốt hơn phương án thoát đơn giản |
| Momentum 20 ngày và Donchian | **Ứng viên nghiên cứu ít tốn công trước** | Dùng dữ liệu đã sửa và cửa sổ mới. Không chọn vì Sharpe đẹp trên đoạn đã xem |
| Carry, đảo chiều, xếp hạng coin, router tự động chọn chiến lược | **Tạm dừng tối ưu hoặc giữ ở chế độ quan sát** | Mở lại khi có giả thuyết mới, dữ liệu đầy đủ và ngân sách kiểm định riêng |
| So khớp ngược về quá khứ, thay lệnh mất giá thành lợi nhuận 0, trộn lệnh không được cấp vốn, sửa chi phí cùng trial | **Loại bỏ hành vi khỏi báo cáo đủ điều kiện** | Giữ bản cũ chỉ để đối chiếu, gắn rõ phiên bản và lỗi đã biết |

Tắt tự thăng hạng chưa vô hiệu hóa mô hình đã nạp. [scoring/ml_predictor.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scoring/ml_predictor.py#L134) nạp mô hình khi khởi tạo. [scoring/orchestrator.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scoring/orchestrator.py#L84) phối hợp điểm 80% quy tắc và 20% ML nếu mô hình sẵn sàng và trả được xác suất. [learning_cli.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning_cli.py#L991) còn truyền cờ yêu cầu thăng hạng trực tiếp. Phải ghi hash mô hình, trọng số hiệu lực và quyết định ở mỗi nhánh. Đánh giá riêng scalp vì đường tín hiệu khác.

## 4. Vì sao một hệ thống nhiều tín hiệu đúng vẫn có thể lỗ

### C1 · Chỉ một số cơ hội được cấp vốn

**Ca C1** chạy trực tiếp trên hàm kiểm định ML. Tạo 20 ngày, mỗi ngày 10 tín hiệu đồng thời, thời gian giữ 1 giờ, tối đa 4 vị thế. Mỗi đợt có 4 lệnh chịu −0,40% và 6 lệnh được +1,00% trước 0,14% chi phí. Xác suất mô phỏng 0,60 hoặc 0,40, AUC 0,60, trung bình ròng tất cả tín hiệu +0,30%. Mô hình chia đều vốn cho 4 chỗ trống. Khi thời gian trùng nhau, tên mã có thể quyết định thứ tự nhận lệnh.

| Thay đổi có chủ đích | Nhận / bỏ qua | Lợi nhuận lũy kế danh mục | Kết luận hiện tại |
|---|---:|---:|---|
| Mã có kết quả xấu đứng trước | 80 / 120 | **−10,2635%** | `GO` |
| Chỉ đổi tên mã để thay thứ tự khi hòa | 80 / 120 | **+18,6805%** | `GO` |
| Kịch bản đầu, chỉ 1 trong 3 cửa sổ có lệnh | 80 / 120 | **−10,2635%** | `GO` |

Chênh lệch 28,94 điểm phần trăm minh họa độ nhạy với phân bổ. Mã chỉ kiểm tra drawdown của danh mục với ngưỡng −20% tại bước này. Các thước đo kỳ vọng và cận dưới chủ yếu dựa trên toàn bộ tín hiệu. Một cửa sổ có lãi và hai cửa sổ thiếu quan sát vẫn được tính nhất quán 1/1. `GO` ở đây là kết quả báo cáo nghiên cứu, không phải một lệnh thật. Bài thử dùng danh mục đơn giản của [learning/backtest.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/backtest.py#L168), tách biệt với trình cấp vốn paper chi tiết.

**Tính riêng kết quả** của tín hiệu, lệnh đủ điều kiện, lệnh được cấp vốn và danh mục sau khi giới hạn rủi ro. Nếu xếp hạng hòa, dùng quy tắc được khóa từ trước, kiểm tra độ nhạy bằng nhiều hoán vị độc lập với kết quả tương lai. Không sửa bằng cách đảo thứ tự mã để thắng C1.

### C7 · Giá vào, phí và cách thoát quyết định điểm hòa vốn

Thử bằng `PaperTradeTracker` trên đường báo giá tổng hợp, không có bước đi xuyên sổ lệnh. Lệnh LONG kế hoạch vào 100, SL 99,80, TP1 100,24, TP2 100,384. Chốt 50% ở TP1, phần còn lại về đúng giá đã khớp hoặc đi đến TP2. Phí 5 điểm cơ bản và trượt giá 2 điểm cơ bản mỗi chiều theo mô hình, tổng gần 14 điểm cơ bản cho một vòng. Một điểm cơ bản bằng 0,01%. Kịch bản cộng thêm 6 hoặc 12 điểm cơ bản **cho cả vòng**. Funding ước lượng theo thời gian rất nhỏ vì chuỗi chỉ kéo dài vài giây. Không có biến động nhảy giá, lệnh đóng do quá hạn hay thanh lý trong phép thử.

| Giá vào | Chi phí thêm | SL, ký hiệu L | TP1 rồi về giá khớp, B | TP1 rồi TP2, W | Tỷ lệ phải tới TP1 nếu q = 50% |
|---:|---:|---:|---:|---:|---:|
| 99,94 | 0 | −0,2800% | +0,0100% | +0,2320% | 69,83% |
| 100,00 | 0 | −0,3399% | **−0,0201%** | +0,1718% | **81,75%** |
| 100,02 | 0 | −0,3598% | −0,0301% | +0,1517% | 85,54% |
| 100,00 | +6 | −0,3998% | −0,0801% | +0,1117% | 96,20% |
| 100,00 | +12 | −0,4597% | −0,1402% | +0,0516% | 110,66% · bất khả thi với giả định này |

Đây là **% trên giá trị danh nghĩa vị thế**, chưa quy về % tài khoản. Trong mô hình ba kết quả với giá trị danh nghĩa bằng nhau, gọi `p` là xác suất tới TP1 trước SL và `q` là xác suất tới TP2 sau khi đã tới TP1.

```text
E = (1 − p) × L + p × [(1 − q) × B + q × W]
p hòa vốn = −L / [(1 − q) × B + q × W − L]
```

Ở mức vào 100, giả sử 75% lệnh tới TP1 và một nửa số đó đi tiếp đến TP2, kỳ vọng vẫn là **−0,0281% giá trị danh nghĩa mỗi lệnh**. Kết quả SHORT đối xứng gần tương đương, với nhánh chốt một phần rồi về giá vào là −0,0199%. Phần lớn khác biệt giữa ba giá vào đến từ khoảng cách tới SL và TP cố định. Không suy ra tỷ lệ thắng thật từ bảng này. Giá chờ tốt hơn làm thay đổi cả tỷ lệ khớp và xác suất thua sau khi khớp.

**Đo riêng** xác suất khớp, khả năng được cấp vốn, xác suất tới từng mốc và lãi thực sau mọi đường thoát. Dùng giá có thể khớp tại lúc quyết định. Ghi `BREAKEVEN_AFTER_PARTIAL` như một sự kiện giá, kèm `net_pnl_usdt` có dấu. So sánh giữ nguyên, chốt toàn bộ ở TP1, giữ tới TP2 và cách dời stop bù phần phí còn lại. Việc dời stop có thể khiến lệnh dừng sớm hơn. Không tự động nới stop, tăng TP, tăng quy mô hay buộc nâng tỷ lệ thắng theo bảng.

Có thể đối chiếu [scalp_engine.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scalp_engine.py#L354), [config/base.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/config/base.py#L397), [learning/_live_matching.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_live_matching.py#L305), [learning/risk_engine.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/risk_engine.py#L233). Đã có tính giá hòa vốn trước chốt một phần. Giá hòa vốn cho phần còn lại cần dùng lượng và phí đã thực hiện.

## 5. Danh sách việc kỹ thuật theo thứ tự phụ thuộc

Ước lượng công sức tương đối. **S** là thay đổi cục bộ kèm test. **M** đi qua vài mô-đun. **L** thay đổi luồng dữ liệu hoặc sổ giao dịch và cần kiểm tra phục hồi. Tách thành các thay đổi nhỏ có thể hoàn tác. Tên P0/P1 ở đây là mức ưu tiên giao việc, khác các giai đoạn P5, P8, P9–P11 của dự án.

### Đợt A · Chặn kết luận sai

#### P0.1 · Kết luận theo danh mục và khóa đường thăng hạng · M

Đối chiếu **ca C1** với [learning/research_report.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/research_report.py#L67), [learning/robustness.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/robustness.py#L212), [learning/trainer.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trainer.py#L366), [learning/pipeline.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/pipeline.py#L210). Kiểm tra cơ bản khi thăng hạng có mốc 20 giao dịch, AUC, Brier và kỳ vọng ròng từng tín hiệu, cùng các ràng buộc khác nếu có mô hình cũ. Báo cáo nghiên cứu dùng mốc 100 lệnh tập cuối, 150 lệnh kiểm định cuốn chiếu. Đó là hai cơ chế khác nhau. Giữ các chặn hiện có đối với chế độ live và đặc trưng chỉ dành cho nghiên cứu.

- [ ] Dùng chung một hàm quyết định có phiên bản cho báo cáo, CLI và lịch huấn luyện. Tách chất lượng dự báo khỏi điều kiện kinh tế. Mọi báo cáo cũ thiếu đầu vào mới chỉ có giá trị tham khảo.
- [ ] Yêu cầu số cửa sổ đã đăng ký, số đã chấm, độ phủ và số ngày có vốn. Ghi cả ngày đứng ngoài. Đừng để một cửa sổ có 200 lệnh che hai cửa sổ rỗng. Phân biệt thiếu dữ liệu với chủ động không giao dịch.
- [ ] Tách `candidate_signals`, `accepted_positions`, `skipped_by_capacity`, `settlement_events` và `active_days`. Trong C1, 20 đợt quyết toán tương ứng 80 vị thế. Dùng PnL và bootstrap theo thời gian của danh mục có vốn. Hủy tư cách xét duyệt nếu lỗ ròng hoặc không đủ dữ liệu.
- [ ] Khóa bằng hash của chiến lược, cấu hình, chi phí, dữ liệu và mô hình. Chặn cả nhánh không có mô hình cũ, gọi trực tiếp CLI, đổi phiên bản cách tính danh mục hoặc thiếu bằng chứng. Không tự thay tệp mô hình đang dùng.

**Đạt khi** C1 lỗ bị loại, C1 thiếu cửa sổ hoặc thiếu mẫu trả về thiếu dữ liệu dù AUC tốt. C1 dương vẫn phải qua đủ điều kiện độc lập. Kiểm tra thêm ca dương hợp lệ để tránh sửa bằng cách trả về thất bại cho mọi trường hợp.

#### P0.2 · Loại dữ liệu tương lai khỏi quá trình chọn tham số · M

**Ca C2** dùng chuỗi 180 ngày, hạt ngẫu nhiên 6, mốc chia ở chỉ số 140. Chỉ đổi giá đóng cửa của ngày đầu ngoài mẫu từ 95% thành 105% giá ngày trước làm lookback thắng trên tập lựa chọn đổi **40 → 20 ngày**. [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L129) tính lợi nhuận tới nến kế tiếp, nhưng [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L201) chia theo chỉ số nến hiện tại. Với cùng dữ liệu và họ `tsmom_vol` trong [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trend_research.py#L378) mới gộp từ PR 85, ba lựa chọn 20/60/120 ngày cũng đổi từ **60 → 20 ngày**. Hai phản ví dụ này chứng minh lỗi chọn tham số có thể xảy ra. Chưa xác định độ lớn sai lệch ở dữ liệu thật.

Trong mã nguồn, [learning/trainer.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trainer.py#L213) tách cuối từ 85% số mốc thời gian. Cửa sổ cuốn chiếu cuối bắt đầu ở 85%, dài khoảng 12% số mốc. Hai tập đánh giá dùng lại phần lớn cùng dữ liệu dù đã có loại các nhãn chồng lấn trong từng lần huấn luyện. Đây là trùng bằng chứng đánh giá, chưa đủ để kết luận mô hình đã học trực tiếp trên nhãn tập cuối.

- [ ] Gắn thời điểm quyết định, thời điểm có thể khớp, thời điểm kết thúc khoản lời/lỗ và thời điểm biết đầu ra. Mẫu dùng chọn tham số chỉ hợp lệ nếu kết quả đã biết trước mốc chia. Loại dòng vắt qua ranh giới. Giữ lịch sử trước mốc để làm nóng chỉ báo một cách nhân quả.
- [ ] Đưa toàn bộ chọn đặc trưng, chuẩn hóa, hiệu chuẩn, chọn quy tắc và kiểm tra cuốn chiếu vào giai đoạn phát triển. Để riêng tập kiểm tra cuối, khóa trước khi mở. Tách theo thời điểm trên tất cả coin. Khi tập cuối đã dùng để sửa chiến lược, chuyển nó thành dữ liệu nghiên cứu và lập kỳ xác nhận mới.
- [ ] Cắt báo cáo tham chiếu tại quyết định forward đầu tiên theo thời điểm kết quả, vì [learning_cli.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning_cli.py#L1088) chỉ đặt cận dưới. Phân biệt lợi suất lũy kế, lợi suất trung bình quy năm, CAGR và các kỳ giữ dài không đều.

**Đạt khi** thay mọi giá, funding và nhãn từ mốc chia trở đi không làm đổi tham số hay thống kê huấn luyện. Các khoảng kết quả kiểm tra cuối và cuốn chiếu không giao nhau. Test có kỳ giữ qua cuối tuần, mất nến và nhiều mã cùng thời điểm.

#### P0.3 · Giá khớp có thể đạt được và dữ liệu bị thiếu · L

**Ca C3–C4** cho thấy khi A được phân bổ 100%, B có dữ liệu liên tục nhưng trọng số 0, chuỗi A từ 100 qua giá thiếu tới 80 có thể cho hai kỳ lợi nhuận 0. Trong SQLite, có giá vào 100 và thiếu giá thoát, báo cáo vẫn ghi 1 kỳ đã quyết toán và −0,07% do chi phí. Đổi chi phí từ 7 lên 14 điểm cơ bản trên cùng trial làm số đó thành −0,14%.

Trong mã nguồn, [learning/rule_paper.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_paper.py#L93) khóa một phần cấu hình, dùng giá đóng 1h đã biết trước khi ghi quyết định. [deploy/paper/paper_momentum.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/deploy/paper/paper_momentum.py#L386) làm tròn xuống đầu giờ rồi dùng giá mở giờ đó. Ví dụ quyết định 11:37 có thể được chấm ở 11:00. Đây là giá tham chiếu trong quá khứ. [learning/rule_paper.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_paper.py#L190) có thể bỏ tỷ trọng khi thiếu giá thoát. [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L135) cũng xét khả năng biết lợi nhuận kỳ sau để quyết định tỷ trọng.

- [ ] Lưu riêng thời gian sự kiện, thời gian nhận, lúc tín hiệu sẵn sàng, quyết định, lúc có thể gửi và giá mô phỏng. Với dữ liệu nến, dùng giá mở của mốc hợp lệ kế tiếp sau quyết định cộng trễ. Với báo giá, dùng phía mua/bán tương ứng nhận được sau mốc đó. Không lấy giá cũ làm giao dịch. Quy ước cho hai sự kiện trùng mili giây phải có thứ tự chứng minh được.
- [ ] Phân biệt không có vị thế, lệnh vào chưa khớp và vị thế có thật trong mô phỏng đang thiếu định giá/giá thoát. Giữ số lượng và vốn đã dùng khi mất dữ liệu. Chặn quyết toán, đánh dấu chờ giá, phục hồi khi dữ liệu về. Nếu hợp đồng bị hủy, dùng sự kiện và giá tất toán có nguồn. Khi không biết, chặn chứng nhận, thêm kịch bản bất lợi riêng.
- [ ] Khóa trial bằng phiên bản, mã sàn và hợp đồng, khung nến, nguồn giá, tuổi tối đa, độ trễ, lịch, rổ coin, chi phí, quy tắc khớp, quy mô và hash code/config. Đổi một trường phải tạo trial mới. Bảo toàn trial cũ, ghi phiên bản và lý do không so sánh trực tiếp.
- [ ] Chạy cùng bộ dữ liệu qua hai đường paper và backtest. Đối soát từng kỳ, turnover do trọng số trôi, chi phí kết thúc và chi phí vị thế mở đầu kỳ. Có ngày bị bỏ qua thì giữ đúng thời gian nắm giữ, chỉ quy năm từ chuỗi thời gian hợp lệ.

**Đạt khi** C3–C4 không biến vị thế thành tiền mặt, không xác nhận kỳ thiếu giá, không cho đổi phí cùng ID. Tại 11:37 không có fill 11:00. Khởi động lại hai lần không tạo giao dịch hoặc chi phí trùng. Phải phân biệt PnL chưa đủ dữ liệu và PnL bằng 0.

#### P0.4 · Kiểm tra đủ kỳ funding trước khi cộng · M

**Ca C5** giả lập hợp đồng có lịch 8 giờ trong 25 giờ giữ lệnh. Lưu mức +0,0001 ở giờ 8 và 24, bỏ giờ 16. [learning/_store_datasets.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_store_datasets.py#L86) trả 0,0002. Kiểm tra đầu và cuối chuỗi không phát hiện khoảng trống bên trong. [learning/rule_paper.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_paper.py#L176) dựa trên mốc cuối, còn [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L78) khởi tạo nhiều khoảng bằng 0.

- [ ] Dùng một dịch vụ xác nhận lịch sử settlement chung cho nhãn, nến, paper, replay và nghiên cứu. Khóa lịch theo từng hợp đồng và từng thời kỳ, tính cả đổi chu kỳ, niêm yết và hủy niêm yết. Đừng mặc định mọi hợp đồng luôn trả phí mỗi 8 giờ.
- [ ] Phân biệt kỳ có rate bằng 0, khoảng không có kỳ phải trả được xác minh, thiếu dữ liệu và dữ liệu xung đột. Kiểm tra mốc thiếu giữa chuỗi, đầu, cuối, trùng và sai nguồn. Lưu nguồn và thời điểm dữ liệu có sẵn.
- [ ] Có thể dùng quy ước mô phỏng `(entry, exit]` nếu được khóa và ghi rõ. Lệnh khớp đúng lúc settlement cần thứ tự sự kiện hoặc đánh dấu bất định. Đối chiếu hai chiều LONG/SHORT và chuyển đổi tên hợp đồng.

**Đạt khi** C5 trả trạng thái chưa đủ thay vì một số hợp lệ. Bổ sung giờ 16 với cùng mức thì tổng rate là 0,0003. Khoảng đã xác nhận không có settlement trả 0. Không cho giá trị dự tính đi vào cột đã quyết toán.

#### P0.4b · Rà lại cơ chế tái cân bằng mới của PR 85 · M

Trong **ca C8**, hai mã A và B có mục tiêu mỗi mã 50%, cả hai tăng từ 100 lên 110, tín hiệu không đổi, vùng miễn tái cân bằng 20%. [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trend_research.py#L90) tính tỷ trọng trôi với mẫu số riêng từng mã. Mỗi mã trở thành 52,381%. [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L138) lại dùng cùng vốn danh mục. Tổng đích đạt **104,762%** và phát sinh turnover **4,762%** dù tỷ trọng danh mục chung vẫn là 50/50 trước chi phí. Phần tăng này phải được giải thích bởi mô hình ngân sách đã chọn.

Trong thử nghiệm khác với duy nhất mã A, yêu cầu `btc_sma=200` nhưng thiếu BTC cho trọng số giống hệt bỏ bộ lọc và vẫn có vị thế. [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trend_research.py#L123) có thể bỏ qua bộ lọc thiếu đầu vào. Chưa kết luận thử nghiệm công bố tại PR 85 thiếu BTC.

- [ ] Chọn một chuẩn kế toán vốn cho tính vùng miễn tái cân bằng và mô phỏng. Nếu chia thành các tài khoản con độc lập, phải có sổ tiền riêng và quy tắc chuyển vốn được ghi nhận. Nếu dùng chung, tính trọng số trôi bằng giá trị từng chân chia cho cùng tổng tài sản ròng, nhất quán thời điểm trừ phí/funding.
- [ ] Khi bộ lọc BTC bắt buộc, kiểm tra định danh hợp đồng, lịch sử đủ dài và độ mới. Nếu không đạt, trả lý do thiếu dữ liệu và cấm chứng nhận. Không âm thầm đổi sang quy tắc khác.
- [ ] Giữ phần cải tiến chọn rổ theo tháng, loại nến khối lượng 0 và ghi nhận số lần thử. [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trend_research.py#L222) che nến thiếu funding hoặc thanh khoản. Phải phân biệt khoảng trống dữ liệu với hủy niêm yết thật. Không dùng khoảng trống kỳ sau để quyết định có giữ vị thế kỳ trước.

**Đạt khi** ca hai mã tăng đều cho turnover 0 tại bước thứ hai trong mô hình chung vốn không chi phí và không thay đổi mục tiêu. Có thêm ca một mã tăng, một mã giảm, LONG/SHORT, một mã thiếu giá, không đủ dữ liệu BTC và chuyển rổ trong lúc còn vị thế. Kiểm tra lại C2 và C3 trên đường `trend-research`.

### Đợt B · Đối soát vị thế, khối lượng và tiền

#### P0.5 · Chốt một phần theo lượng có thể khớp · M

Ở **ca C6**, [learning/_setup_registration.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_setup_registration.py#L455) dùng `partial_tp_fraction or 0.5`. Đặt 0,0 vẫn lưu 0,5. Với quy tắc giả lập bước lượng 0,1 và vị thế 0,3, [learning/execution_simulator.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/execution_simulator.py#L89) xử lý bước khi vào nhưng [learning/_live_matching.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_live_matching.py#L311) tính chốt 50% tương đương 0,15. Đây là tỷ lệ dùng cho PnL, chưa có bằng chứng về lệnh thật 0,15.

- [ ] Chỉ áp dụng mặc định nếu giá trị thiếu. Định nghĩa rõ ba cách thoát **toàn bộ ở TP1**, **chốt một phần rồi quản lý phần còn lại**, **toàn bộ ở TP2**. Số 0 phải được lưu nguyên. Xác định hành vi tương thích với phiên bản cũ và đồng nhất với nhánh xử lý nến.
- [ ] Dùng lượng hợp đồng, bước lượng, bước giá, khối lượng tối thiểu và quy tắc đóng vị thế đúng loại lệnh tại thời điểm đó. Lưu số lượng thực hiện từng lần. Không mặc định hạn mức lệnh mở áp dụng nguyên xi với lệnh giảm vị thế. Tính phí và funding theo phần còn lại.
- [ ] Khóa chính sách làm tròn trước thử nghiệm. Ví dụ với 3 bước có thể chốt 1 bước và giữ 2 nếu cả hai hợp lệ. Khi chỉ có 1 bước, chọn phương án thoát toàn bộ hoặc bỏ chốt một phần đã định trước. Nếu giá nhảy qua cả hai TP, báo đúng cấp mục tiêu và giá thực hiện. Hiện đường báo giá có thể dùng nhãn `TP1` cho cả TP2.
- [ ] Khi thiếu quy tắc/thanh khoản, cho phép ghi tín hiệu nghiên cứu với lý do, chặn dùng nó làm vốn đủ điều kiện. Trong C6 bỏ cả metadata và khối lượng bid/ask vẫn được cấp 44 USDT mô phỏng. Tại min notional 50 USDT với độ sâu đã giới hạn, portfolio từ chối nhưng tracker vẫn hoàn thành. Tách hai kết quả trong mọi bảng.

**Đạt khi** cấu hình 0, 0,5 và 1 có hành vi đúng đặc tả. Kiểm thử 1, 2, 3 và 11 bước, cả LONG/SHORT, gap qua TP2, thiếu độ sâu và khởi động lại sau TP1. Luôn có `lượng vào = tổng lượng đã thoát + lượng còn mở` và không phát sinh khối lượng âm, lẻ trái quy tắc hoặc tăng vị thế.

#### P0.6 · Một sổ sự kiện làm nguồn tính tiền · L

Trong **ca C6** với vốn 100 USDT và vị thế 30 USDT, ngay khi mở, `cost_r` còn trống, giá giữa tạo PnL −0,0015 USDT và equity 99,9985. Riêng chi phí vào giả định 7 điểm cơ bản là 0,021 USDT. Nếu giữ cùng cách định giá giữa và ghi nhận chi phí vào ngay, equity còn 99,9775 USDT trước dự phòng thoát. Khi đã chốt một phần, `cost_r` vẫn trống. Đến lúc đóng tại giá vào, tracker ghi `BREAKEVEN_AFTER_PARTIAL` nhưng lãi ròng của vị thế là **−0,006025 USDT**. Không trừ nguyên khoản dự phòng cả vòng thêm một lần.

Trong mã nguồn, [learning/_portfolio_reporting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_portfolio_reporting.py#L143) và [learning/_portfolio_equity.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_portfolio_equity.py#L158) có đường dùng chi phí 0 khi chưa có `cost_r`. [learning/economic_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/economic_portfolio.py#L344) có đối chiếu funding lịch sử, nhưng đang dùng notional vào lệnh và coi đó là dữ liệu chẩn đoán. [learning/economic_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/economic_portfolio.py#L521) chặn `runtime_funding_is_context_estimate` khi có lệnh được cấp vốn. Đây là chốt bảo vệ hữu ích.

- [ ] Lưu bất biến các sự kiện đặt chỗ, từ chối, khớp, giảm vị thế, phí, funding, điều chỉnh, giải phóng vốn và tất toán. Tối thiểu có ID duy nhất, strategy/trial/account, nguồn, thời điểm phát sinh và thời điểm biết, chiều, lượng, giá, tiền, đơn vị và phiên bản. Ghi nguyên tử, chống phát lại trùng. Hiệu chỉnh bằng sự kiện bù, giữ bản gốc.
- [ ] Tách giá tham chiếu, giá trung bình thực hiện và giá định giá rủi ro. Giá mua/bán đã chứa spread. Nếu đã đi xuyên sổ và tính giá bình quân thì chỉ cộng phần trượt còn thiếu. Ghi riêng chi phí đã phát sinh và dự phòng chi phí thoát. Đừng đánh phí hai lần.
- [ ] Với hợp đồng tuyến tính USD-M, ký hiệu chiều +1 cho LONG, −1 cho SHORT. Lượng cơ sở bằng số hợp đồng nhân hệ số hợp đồng. Dòng tiền funding ở mỗi kỳ xấp xỉ `−chiều × lượng cơ sở còn giữ × mark tại kỳ × rate` theo quy ước đã xác minh. Dùng số quyết toán có nguồn nếu có. Không có mark/lịch đáng tin thì đưa sang chờ đối chiếu.
- [ ] Giữ ước tính phục vụ sizing và theo dõi tạm. Khi có settlement, dùng bút toán đối soát thay ước tính đúng một lần. Không để dữ liệu được công bố muộn thay đổi quyết định đã xảy ra. Tách báo cáo tại thời điểm ra quyết định và báo cáo đã quyết toán sau đó.
- [ ] Dùng chung sổ cho dashboard, high-water mark (đỉnh vốn), drawdown, ngắt lệnh, phân bổ và báo cáo. Nếu lượng ký quỹ chỉ được giải phóng lúc đóng cuối trong phiên bản hiện tại, giữ rõ quy ước đó đến khi có mô hình giải phóng và test riêng.
- [ ] Chỉ gỡ điều kiện chặn funding **trên từng báo cáo đã đối soát** khi toàn bộ dòng tiền có nguồn, thời gian và lượng đúng. Không xóa kiểm tra toàn cục. Đóng băng báo cáo cũ, tạo phiên bản và hash kế tiếp.

**Công thức kiểm tra chéo**, với PnL giá đã dùng giá thực hiện, không tính lặp phần đã chốt hay trượt giá đã nằm trong giá khớp.

```text
Equity = vốn đầu + nạp ròng + PnL giá đã chốt + PnL giá phần còn mở
         + dòng tiền funding có dấu − phí đã phát sinh − chi phí khác chưa nằm trong giá
Tiền khả dụng = equity theo chính sách rủi ro − ký quỹ đã dùng − khoản dự phòng chưa hạch toán
```

**Đạt khi** đối chiếu từng sự kiện với phép tính độc lập, chênh lệch tối đa theo đơn vị làm tròn tiền đã công bố. Với dữ liệu tổng hợp không làm tròn, chọn sai số số học 0,000001 USDT. Ca funding ví dụ LONG 3 đơn vị, mark 100 rate 0,01%, sau đó giảm còn 2 đơn vị, mark 110 rate 0,02%, tổng dòng tiền là −0,074 USDT. SHORT đảo dấu. Chạy lại, khởi động lại hoặc đổi thứ tự nhập dữ liệu muộn không ghi tiền hai lần. Vị thế đã từ chối không phát sinh PnL của tài khoản.

#### P0.7 · Đồng hồ scalp và độ phủ tín hiệu · M

Theo mã nguồn, [ta_engine.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/ta_engine.py#L657) lấy mốc đóng khung dữ liệu nền. [scanner_core.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scanner_core.py#L343) còn lấy nến nhỏ cho scalp. [learning/_setup_registration.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_setup_registration.py#L394) gắn ID và thời gian theo `ta.as_of_ms`. [learning/_live_matching.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_live_matching.py#L223) tính hạn từ thời gian tín hiệu. [learning/scalp_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/scalp_research.py#L149) bỏ bản ghi forward có độ lệch tạo tín hiệu từ 300.000 ms trở lên.

Trong **ca C6**, nếu mốc TA cũ hơn thời điểm tạo 12 phút, ID giữ mốc cũ. Cửa sổ 12 nến 5 phút chỉ còn 48 phút sau lúc tạo. Gửi lại cùng mã, chiều và mốc TA sau khi lệnh trước đóng có thể bị đánh dấu trùng. Matcher đã kiểm tra báo giá không đi trước lúc tạo. Rủi ro cần đo là sai tuổi tín hiệu, trùng ID và bỏ sót mẫu forward.

- [ ] Lưu riêng `feature_available_at`, `signal_decided_at`, `created_at`, `exchange_event_at`, `received_at`, `fill_eligible_at`. Xác định mốc nến 1m/5m mới nhất thực sự được dùng. Chọn một gốc tính hạn có lý do, không đổi thời gian chỉ để lọt qua kiểm tra.
- [ ] ID phân biệt chiến lược, chính sách, mã, chiều, nến kích hoạt và ý định mới. Phát lại đúng một ý định không tạo bản ghi mới. Lưu lý do từng lần bỏ qua, kể cả không đủ dữ liệu.
- [ ] So sánh đường `SCALP_ONLY`, `HYBRID`, `SWING_ONLY` tại [scanner_core.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scanner_core.py#L618), [scanner_core.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scanner_core.py#L810), [learning/pipeline.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/pipeline.py#L125) và [agent_wave_tracker.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/agent_wave_tracker.py#L242). Có đường sinh tín hiệu và đăng ký riêng. Đo phễu từng điểm vào trước khi kết luận thiếu hoặc trùng giao dịch.
- [ ] Ghi toàn bộ cơ hội trước khi cắt top 5 nếu muốn thử đổi xếp hạng. Hiện [scanner_core.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/scanner_core.py#L365) xếp theo xác nhận, còn [learning/_setup_registration.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_setup_registration.py#L468) ghi điểm 85/75 và tổng 85. Những giá trị này chưa phải xác suất có lời được hiệu chuẩn.

**Đạt khi** kiểm thử ở độ trễ 0 giây, 299 giây, 300 giây và 12 phút. Phân loại được đúng hạn, lỗi thời, trùng và thiếu mốc. Không lọc âm thầm, không đếm hai lần, không xuất hiện thông tin tương lai. Báo độ phủ theo chế độ và phút trong chu kỳ 15 phút.

### Đợt C · Chứng minh phương án cải thiện có giá trị

#### P1.1 · Độ sâu, độ trễ và chi phí thực hiện · L

- [ ] [config/execution.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/config/execution.py#L9) đặt tuổi báo giá vào mặc định 2 giây. Ở đường có sổ nhiều mức, độ sâu đã lưu có thể được xem xét đến 900.000 ms và [learning/_book_walk_entry.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_book_walk_entry.py#L53) dịch mức giá theo giá tốt nhất mới. Đây là ước lượng, không chứng minh thanh khoản còn tồn tại. Ghi rõ có hay không có ladder ở từng đường chạy.
- [ ] So sánh mô hình chỉ dùng khối lượng tại giá tốt nhất với mô hình nhiều mức có dữ liệu hợp lệ cả khi vào, dừng lỗ và chốt. Nếu thu sổ cục bộ, kiểm tra thứ tự cập nhật và đồng bộ lại sau khoảng trống. Khóa tuổi hợp lệ dựa trên dữ liệu ghi nhận. Khi không đủ, hạ độ tin cậy hoặc chặn xét duyệt. Không giả định lệnh giới hạn chạm giá là khớp toàn bộ.
- [ ] Ghi phân vị 50/95/99 của trễ nguồn → nhận → quyết định → sẵn sàng khớp, thời gian đợi SQLite, hàng đợi và độ cũ sổ. Phát lại theo thứ tự nhận. Kiểm tra khớp một phần, tin đến muộn, mất kết nối, trượt khi gap, mất thanh khoản lúc thoát. Tách chi phí theo mã, khung giờ, quy mô và mức biến động.
- [ ] Tách giá trị dự tính và chi phí thực hiện. Theo dõi giá sau khớp 1/5/30/60 giây theo chiều giao dịch để định lượng tình trạng hay được khớp ngay trước khi giá chạy bất lợi. Thử cả cấu hình phí tài khoản có bằng chứng lẫn phí taker thận trọng. Không giả định luôn là maker.

**Đạt khi** phát lại cùng dữ liệu và cấu hình cho cùng sổ, dữ liệu tương lai không thay đổi quyết định cũ. Báo cáo riêng tỷ trọng lệnh dùng dữ liệu xấp xỉ. Tăng chi phí trên cùng các fill cố định không thể làm PnL tốt hơn. Khi cho phép phân bổ lại, trình bày riêng tác động do tập lệnh thay đổi.

#### P1.2 · Phân bổ vốn hữu hạn và đánh giá ML đúng mục tiêu · L

[learning/economic_payoff.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/economic_payoff.py#L124) đã có ước lượng xác suất khớp nhân kỳ vọng R theo lãi/lỗ. Tái sử dụng mô-đun này. Khoảng dự đoán cho một cơ hội khác với khoảng tin cậy của lợi nhuận trung bình. [learning/scalp_replay.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/scalp_replay.py#L89) tổng hợp `paper_trades` để chẩn đoán tín hiệu. Đo tài khoản phải ghép cả `paper_portfolio_positions` và sổ tiền.

- [ ] Dựng nhánh hiện tại và nhánh thay đổi trên **hai tài khoản mô phỏng độc lập**, cùng tiền đầu, thời gian, cơ hội, giới hạn, phí và dữ liệu thị trường. Bảo toàn thứ tự khi nhận sự kiện. Nếu gom nhóm để chọn trong cùng thời điểm, tính cả thời gian phải chờ. Không nhìn lệnh đến sau để lấy chỗ của lệnh trước.
- [ ] So sánh thứ tự hiện tại, quy tắc đơn giản chỉ dùng thông tin đã biết, rồi ứng viên xếp hạng theo USDT tăng thêm. Đầu vào có thể gồm xác suất khớp và đủ vốn, lời/lỗ ròng theo lượng được phép, thời gian chiếm vốn, tương quan và rủi ro đuôi. Kiểm tra chi phí cơ hội bằng cách phát lại cả danh mục có và không có thay đổi. Không nhân chồng xác suất và chi phí đã nằm trong nhãn.
- [ ] Ước lượng theo từng chiến lược và phiên bản. Giữ lệnh bị từ chối làm thông tin đối chứng, không ghi tiền vào tài khoản. So sánh mô hình 80/20, thuần quy tắc, sau đó mới thử ML chỉ lọc hoặc xếp hạng. Nếu ML không thay đổi quyết định, ghi tác động bằng 0.
- [ ] Đánh giá Brier, đường hiệu chuẩn theo nhóm dự báo, số mẫu và lợi nhuận ròng thực hiện trong từng nhóm. Hiển thị mức suy giảm khi chuyển từ nghiên cứu sang forward. Không dùng độ chính xác, điểm 85 hoặc số tín hiệu thay cho kết quả kinh tế.

**Đạt khi** tổng tiền từng nhánh khớp sổ, mỗi cơ hội có đúng một trạng thái cuối và lý do. Có báo cáo chênh lệch do lựa chọn, kích thước, chi phí, vốn bị chiếm và lệnh bị thay thế. Nếu nhánh chỉ có dữ liệu sau cắt top 5, giới hạn kết luận trong top 5.

#### P1.3 · Rủi ro và phục hồi · M

- [ ] Giữ trần paper hiện có của [config/base.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/config/base.py#L1043). Mặc định vốn 100 USDT, ngân sách rủi ro mỗi lệnh 1%, tổng 4%, cùng chiều 3%, giới hạn ký quỹ mỗi lệnh 2,2%. Có ngắt theo lỗ đã thực hiện trong ngày 3%, drawdown vốn 10% và chuỗi 4 lệnh lỗ, cùng kiểm soát tương quan và thanh lý. Kiểm tra cấu hình hiệu lực khi chạy. Đây là ngưỡng vận hành, tổn thất thực khi gap có thể vượt ngưỡng.
- [ ] [learning/_portfolio_risk_gates.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/_portfolio_risk_gates.py#L49) tách lỗ đã chốt theo ngày UTC và sụt giảm equity. Bổ sung phép thử lỗ ngày nếu đóng ngay theo giá thực hiện bảo thủ và tổn thất nếu nhiều stop cùng bị xuyên. Tính từ cùng thời điểm để tránh cộng trùng phần đã giảm trong equity. Chặn vào mới khi dữ liệu định giá không đủ.
- [ ] Đo cụm cùng chiều với BTC và ngành, rủi ro tập trung, tỷ lệ ký quỹ, bậc ký quỹ duy trì, mark thanh lý và lỗ đuôi. Thử biến động đồng loạt, phí tài trợ tăng, mất báo giá, khớp thoát một phần, tiến trình dừng giữa giao dịch và phát lại trùng. Khóa lệnh mới vẫn phải cho phép giảm rủi ro.
- [ ] So sánh ít nhất cấu hình vốn mặc định và các mức vốn thử nghiệm khác do người vận hành chọn. Với vốn giả lập 100 USDT và rổ 20 mã chia đều, mỗi chân chỉ khoảng 5 USDT trước làm tròn ở tổng danh nghĩa 1 lần vốn. Kiểm tra khả năng giao dịch từng chân theo hợp đồng tại thời điểm đó. Không tăng đòn bẩy để ép đủ điều kiện.

**Đạt khi** không chi trùng tiền, không chấp nhận lệnh vượt giới hạn. Sau phục hồi, vị thế, vốn, đỉnh vốn, funding và trạng thái ngắt giống lần chạy liên tục. Đo độ trễ trước/sau trên cùng tải. Không đặt huấn luyện hoặc truy vấn nặng vào đường khớp.

## 6. Phương án tìm lợi thế sau khi A–C đạt

Thứ tự dưới đây phản ánh giá trị thông tin và chi phí kiểm chứng. Không có căn cứ xếp hạng xác suất sinh lời của những ý tưởng chưa được thử. Chỉ chạy thí nghiệm có phạm vi đã khóa. Dữ liệu đã xem ở các PR chỉ dùng để phát triển.

| Ưu tiên | Thí nghiệm | Thiết kế đối chứng và lợi ích cần đo | Công sức / lý do dừng |
|---|---|---|---|
| 1 · A1 | Momentum 20 ngày | Giữ nguyên quy tắc đã có, đối chiếu giữ tiền 0% lợi tức giả định, BTC và rổ đều trọng số có cùng chi phí, mức rủi ro tương đương. Tách LONG/SHORT và kiểm tra phần lợi nhuận do bán khống trong thị trường giảm | S–M sau sửa sổ. Dừng nếu không vượt đối chứng, trễ hợp lý làm mất lợi thế hoặc phần lớn rổ không thể đặt theo vốn |
| 2 · A2 | Xếp hạng swing đơn giản | Giữ mọi điều kiện khác, so thuần quy tắc với phối hợp ML hiện tại. Sau đó bỏ từng nhóm bộ lọc trên cùng cơ hội. Đo số quyết định khác, số USDT tăng thêm và mức sụt giảm | M. Thu hồi quyền quyết định của mô-đun làm giảm kết quả đủ độ tin cậy. Nếu tương đương trong biên đã đăng ký, ưu tiên cấu hình ít chi phí |
| 3 · A3 | Donchian và quản lý biến động | Dùng quy tắc PR 85 đã gộp sau khi C2, C3 và C8 đạt. So rổ cố định với danh sách đủ điều kiện theo từng tháng, gồm cả mã sau này biến mất. Thử trễ 1 ngày, gấp đôi phí và khớp theo khối lượng hợp lệ | M. Dừng nếu lợi thế phụ thuộc chọn trước coin sống sót, một giai đoạn hay độ trễ phi thực tế |
| 4 · A4 | Scalp xét chi phí trước khi vào | So bản hiện hành với bản lọc đường thoát còn lời sau chi phí theo giá thực hiện, rồi mới thay từng cách thoát ở C7. Báo số lệnh mất đi, lãi trên mỗi cơ hội và trên ngày, độ trễ, chi phí thu dữ liệu | L. Tạm dừng nếu chưa có báo giá đủ chi tiết. Nếu cả phương án thuận lợi khả thi cũng không bù chi phí trong cấu trúc cố định, bỏ cơ hội đó |
| 5 · A5 | Carry, mô hình mới, bộ chọn chế độ | Chỉ mở lại nếu có giả thuyết truy nguyên được. Với carry phải đo funding nhận ròng, lỗ giá, chênh lệch cơ sở, tái cân bằng, ký quỹ và rủi ro hai chân. Router phải cạnh tranh với phương án tĩnh có thể đứng ngoài | L. Chưa dành ưu tiên tính toán, không bật tự chuyển chiến lược để cứu kết quả âm |

**Để tiết kiệm chi phí**, sửa sổ và thu dữ liệu chất lượng ngay. Chạy A1 và A2 trước. A3 là nghiên cứu riêng sau khi chuẩn hóa phép tính tái cân bằng. Chỉ cấp thời gian tính toán lớn cho A4 nếu có độ phủ báo giá, dữ liệu kích thước lệnh và lý do kinh tế cụ thể. Không biến bảng trên thành lưới thử mọi tổ hợp.

### Khi nào nên sửa hoặc bỏ một chiến lược

| Hiện tượng trên các giai đoạn độc lập | Hướng hành động |
|---|---|
| Lợi nhuận gộp đã âm sau khi sửa dữ liệu | Dừng chỉnh phí và sizing để cứu ý tưởng. Xem lại tín hiệu, hướng, thời gian nắm giữ hoặc loại bỏ giả thuyết |
| Gộp dương, sau phí âm | Đo phần mất do turnover, spread, trượt, funding. Thử giảm tần suất hoặc bỏ lệnh biên thấp. Dừng nếu chi phí khả thi tốt nhất vẫn vượt lợi thế |
| Tín hiệu dương, danh mục âm | Sửa ưu tiên, sức chứa, phân cụm và thời gian chiếm vốn. Không tăng số vị thế hay nới trần trước khi có kiểm định |
| Backtest dương, forward âm | Kiểm tra giờ khớp, lựa chọn rổ, độ trễ, sai khác vốn, trôi phân phối và thử quá nhiều. Giữ nguyên phiên bản thất bại để đối chiếu |
| Lợi nhuận chỉ đến từ vài ngày, vài coin hoặc beta thị trường | Thử bỏ từng cụm, đánh giá phần vượt đối chứng sau điều chỉnh rủi ro. Giảm kết luận nếu lợi nhuận không bền |
| Sau phí giao dịch dương, sau hạ tầng âm | Cắt tác vụ đắt không có giá trị tăng thêm. Nếu vẫn âm, giữ ở dạng công cụ quan sát hoặc dừng vận hành liên tục |

## 7. Điều kiện ra quyết định và chi phí để thực sự có lãi

### Đợt D · Không tối ưu theo một con số

1. **Khóa trước khi chạy** các giả thuyết, tập cơ hội, bộ lọc, cửa sổ phát triển và kiểm tra, định nghĩa thời gian, vốn, benchmark, chi phí, danh sách biến thể, số lần thử, quy tắc dừng, mức cải thiện tối thiểu và nguồn dữ liệu. Lưu cả kết quả thất bại hoặc bị chặn. Không xem tập cuối mỗi ngày rồi sửa cấu hình. Quy tắc dừng vì an toàn hoạt động liên tục.
2. **Dùng cùng tập cơ hội** với danh sách coin được biết tại từng thời điểm, dữ liệu trước niêm yết bị loại, sự kiện hủy niêm yết được xử lý, lịch funding đầy đủ. Ghi cả ngày không giao dịch. Kiểm tra quy tắc trên tăng, giảm, đi ngang, biến động mạnh/yếu theo nhãn xây dựng từ quá khứ. Tránh chọn riêng giai đoạn đẹp sau khi thấy kết quả.
3. **So sánh ghép cặp theo ngày** bằng cách tính tiền ròng từng nhánh, chênh lệch ứng viên trừ đối chứng và khoảng tin cậy theo các khối ngày liên tiếp. Báo cả đường vốn định giá khi đang mở và tiền đã quyết toán. Chênh lệch giữa hai đường phải giải thích được. Đừng xem nhiều lệnh cùng một cú biến động là các quan sát độc lập.
4. **Tính mọi lần thử** bằng các công cụ hiện có trong [learning/experiment_matrix.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/experiment_matrix.py), [learning/research_cohort.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/research_cohort.py), [learning/economic_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/economic_portfolio.py#L560) và [learning/economic_evidence.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/economic_evidence.py#L20). Hiệu chỉnh theo số thử nghiệm. Khoảng tin cậy và độ bền của chênh lệch quan trọng hơn việc thắng một lần.
5. **Giữ mốc hiện hành của P9** cho nhánh có vị thế được cấp vốn. Mặc định cần tối thiểu 200 vị thế đóng mỗi nhánh, 30 ngày quan sát, 30 khối ngày có quyết toán ở ít nhất một nhánh, khối lấy mẫu liên tiếp dài 7 ngày, tối thiểu 1.000 lần lấy mẫu, α tối đa 0,05 chia ngân sách thử. Cần `draws × adjusted_alpha ≥ 20`. Ví dụ nếu thử 10 biến thể ở α = 0,05 thì dùng ít nhất 4.000 lần. Trần drawdown 10% và CVaR 95% là 5% theo định nghĩa của phiên bản hiện tại. CVaR là mức lỗ trung bình trong nhóm 5% ngày xấu nhất, ở đây chuẩn hóa theo vốn đầu.
6. **Cận dưới lợi nhuận** tuyệt đối của ứng viên phải dương, cận dưới mức cải thiện phải vượt mức tối thiểu đã đăng ký. Lặp lại với +6 và +12 điểm cơ bản mỗi vòng, tăng trễ và giảm độ sâu. Trong từng kịch bản bất lợi phải còn lời và cải thiện hơn mức tối thiểu theo chính sách. Kiểm tra thêm phí gấp đôi hoặc quyết định trễ một ngày cho chiến lược ngày. Loại báo cáo còn điều kiện chặn.
7. **Chỉ bắt đầu giai đoạn theo dõi mới sau khi khóa phương án.** Ghi tín hiệu trước khi biết kết quả kể cả những lệnh bị loại. Không bù quyết định đã bỏ lỡ. Cảnh báo ngay nếu lệch nguồn, trễ, phí, tỷ lệ từ chối hoặc mức sụt giảm vượt giới hạn định trước. Chỉ kết luận tại kỳ đã đăng ký.

Các mốc P9 là điều kiện tối thiểu của một luồng nghiên cứu trong repo. Không biến 200 lệnh, 30 ngày, 500 lệnh, Sharpe 1 hay bất kỳ con số riêng lẻ nào thành bảo đảm có lãi. Chiến lược ngày cần giao thức riêng theo số kỳ độc lập, hiệu ứng tối thiểu có giá trị và độ rộng khoảng tin cậy. Mốc 120 nến và Sharpe 0,5 của [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/rule_portfolio.py#L186) chỉ là bước sàng lọc. [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/learning/trend_research.py#L331) đặt mức riêng cho xu hướng, trong đó có tối thiểu 365 nến và xác suất Sharpe sau điều chỉnh số lượt thử từ 0,95. Không chia một lệnh thành nhiều mảnh để đủ mẫu, không hạ sàn P9 cho nhánh khác. Nếu chưa đủ quan sát, kéo dài nghiên cứu hoặc dừng vì chi phí.

### Lợi nhuận kinh doanh sau chi phí cố định

```text
Lãi giao dịch ròng = PnL giá sau khớp + funding có dấu − phí và chi phí chưa nằm trong giá
Lãi vận hành = lãi giao dịch ròng − máy chủ − dữ liệu − API/AI − chi phí vận hành khác
Mức sinh lời hòa vốn do chi phí cố định = chi phí cố định mỗi tháng / vốn bình quân trong tháng
```

Ví dụ hoàn toàn giả định nếu hạ tầng, dữ liệu và AI hết **10 USDT/tháng** và đã trừ hết chi phí giao dịch.

| Vốn mô phỏng bình quân | Lãi giao dịch mỗi tháng chỉ để bù 10 USDT | Tỷ lệ trên vốn |
|---:|---:|---:|
| 100 USDT | 10 USDT | 10% |
| 1.000 USDT | 10 USDT | 1% |
| 5.000 USDT | 10 USDT | 0,2% |

Đây là minh họa độ nhạy, không phải khuyến nghị nạp thêm vốn. Chạy mô hình với hóa đơn thật, thời gian hoạt động thật và khả năng khớp lại theo quy mô. Với chi phí 10 USDT cho tháng 30 ngày, riêng mức hòa vốn tuyệt đối khoảng 0,333 USDT/ngày. Nếu hai nhánh cùng dùng hạ tầng, chỉ đưa **phần chi phí tăng thêm** vào so sánh chênh lệch. Nếu đã trừ chi phí trong dòng tiền thì không lại cộng vào ngưỡng. Ghi rõ phép tính trước thuế, giả định về USDT và những chi phí chưa đo.

### Quyết định đề xuất cho mỗi phiên bản

| Trạng thái | Khi nào dùng | Hành động |
|---|---|---|
| `BLOCKED` | Sai dấu thời gian, sai sổ, thiếu dữ liệu thiết yếu, nguồn không xác thực hoặc cấu hình thay đổi giữa kỳ | Sửa phép đo, giữ bản lỗi, tạo bản mới |
| `INSUFFICIENT_DATA` | Phép đo hợp lệ nhưng thiếu quan sát hoặc cửa sổ theo kế hoạch | Tiếp tục ghi nhận nếu còn ngân sách nghiên cứu |
| `NO_GO` | Đã đủ dữ liệu theo kế hoạch nhưng không vượt cổng lợi nhuận, rủi ro hoặc kiểm tra bất lợi | Dừng phiên bản. Ghi rõ chưa đủ bằng chứng dương hay có bằng chứng gây hại. Không tự đảo LONG/SHORT |
| `PAPER_REVIEW` | Vượt đủ cổng và kỳ xác nhận đã khóa | Chuyển người phụ trách duyệt kết quả paper, phân tích trường hợp thất bại và mức vốn khả thi. Không tự bật tiền thật |

## 8. Kiểm thử, công cụ và giới hạn rà soát

**Phạm vi rà soát** gồm mã tại SHA trên và các PR liên quan. Đã chạy các ca C1–C8 với phần mã liên quan trong môi trường cục bộ, SQLite tạm, Python 3.12, NumPy 2.3.5, pandas 2.2.3, scikit-learn 1.8.0. Thay riêng bộ ghi log `utils.logger` bằng logging chuẩn trong môi trường thiếu phụ thuộc. Chạy trực tiếp 5 hàm kiểm thử của [tests/test_rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/tests/test_rule_portfolio.py) và 10 hàm không phụ thuộc pytest của [tests/test_trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/tests/test_trend_research.py). Cả 15 đạt. Đã bỏ qua hai hàm cần pytest trong mô-đun xu hướng. Các hàm đó chưa bao phủ hết các phản ví dụ ở phụ lục.

**Giới hạn kiểm chứng** gồm việc chưa chạy toàn bộ pytest/CI, chưa huấn luyện lại mô hình và chưa xác minh độc lập các số liệu thị trường trong PR. Chưa có dữ liệu tài khoản hay hóa đơn thật. Chưa sửa kho mã, chưa gửi lệnh, chưa triển khai. Các đề xuất không bảo đảm sinh lời.

**Khi triển khai**, dùng checkout sạch, môi trường ảo cô lập, cấu hình mặc định dành cho test và DB tạm. Đối chiếu [.github/workflows/ci.yml](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/.github/workflows/ci.yml) nếu HEAD đã đổi. Chạy từng nhóm phù hợp, sau đó mới chạy toàn bộ.

```bash
python -m pip install -r requirements.txt pytest
python -m pytest -q tests/test_research_report.py tests/test_robustness.py tests/test_learning_pipeline.py
python -m pytest -q tests/test_rule_portfolio.py tests/test_trend_research.py tests/test_rule_paper.py tests/test_paper_momentum.py
python -m pytest -q tests/test_funding_dataset_queries.py tests/test_realized_funding_replay.py
python -m pytest -q tests/test_live_price_matching.py tests/test_p8_sizing_correctness.py tests/test_book_walk_entry.py
python -m pytest -q tests/test_p5_scalp_research.py tests/test_scalp_runtime.py tests/test_paper_recovery.py
python -m pytest -q tests/test_p9_portfolio_replay.py tests/test_economic_evidence.py tests/test_economic_payoff.py
python -m pytest -q tests/test_portfolio_drawdown.py tests/test_portfolio_guard_intrabar.py tests/test_paper_only_guard.py
python -m compileall -q .
python -m pytest tests/ -q
```

Nếu đổi dashboard, chạy thêm các kiểm tra JavaScript theo CI. Bổ sung test hồi quy còn thiếu, gồm cả ca dương, ca âm, giá trị ranh giới và kiểm tra phát lại sau lỗi. Đọc [docs/P9_P11_RESEARCH.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/docs/P9_P11_RESEARCH.md), [docs/P8_SIZING_CORRECTNESS.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/docs/P8_SIZING_CORRECTNESS.md) và [docs/P5_SCALP_RESEARCH.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/docs/P5_SCALP_RESEARCH.md). Dùng công cụ [portfolio_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/portfolio_research.py) và [ops/research_capture.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/5f9b8ce60f4069422606d68a7df2729fbf3365ed/ops/research_capture.py) theo trợ giúp của đúng phiên bản trong môi trường riêng. Dữ liệu thu thập quan sát chưa tự đủ điều kiện xác nhận lợi nhuận.

### Nguồn bên ngoài dùng để kiểm tra giả định

- [Binance Futures — cách tính phí](https://www.binance.com/en/support/faq/detail/360033544231). Phí phụ thuộc loại giao dịch và bậc tài khoản. Mức 5 điểm cơ bản là giả định dùng trong ví dụ của repo.
- [Binance Futures — funding](https://www.binance.com/en-IN/support/faq/detail/360033525031). Kiểm tra giá trị vị thế theo mark và lịch riêng từng hợp đồng.
- [Binance — duy trì sổ lệnh cục bộ](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/How-to-manage-a-local-order-book-correctly). Đối chiếu chuỗi cập nhật và quy trình đồng bộ lại.
- [Bailey, Borwein, López de Prado và Zhu — The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf). Lý do phải tính cả các lần thử thất bại và giữ giai đoạn xác nhận độc lập.

## 9. Mẫu đầu ra bắt buộc cho agent

Mỗi đợt bàn giao cần có bản thay đổi, test và báo cáo tái lập được. Giữ dữ liệu lớn và bí mật ngoài Git.

- [ ] Ghi SHA đầu/cuối, phiên bản schema, phạm vi sửa, khác biệt với SHA đánh giá, migration, cách phục hồi bản trước và những gì chưa làm.
- [ ] Mỗi C1–C8 có trạng thái đã tái hiện, đã sửa, khác do phiên bản hoặc chưa xác minh. Đính kèm đầu ra trước/sau và lệnh test. Không sửa test cũ để che sai lệch.
- [ ] Ghi bản đăng ký thử nghiệm đã khóa, mã băm nguồn, dữ liệu, cấu hình và mô hình. Cung cấp danh sách lệnh từ chối cùng lý do, sổ sự kiện, đường vốn, báo cáo đối soát và kỳ thiếu dữ liệu.
- [ ] Tách số liệu tín hiệu khỏi tài khoản. Báo số cơ hội → đủ điều kiện → quyết định → có giá khớp → được cấp vốn → đóng → đã đối soát. Ghi tỷ lệ mất mẫu và không dùng lệnh từ chối làm lợi nhuận.
- [ ] Tổng hợp kết quả theo mẫu dưới đây. Mọi ô chưa có dữ liệu phải ghi lý do. Không điền 0 thay cho dữ liệu thiếu.

| Chỉ tiêu cùng giai đoạn và vốn | Đối chứng | Ứng viên | Chênh lệch và độ bất định |
|---|---|---|---|
| Số ngày quan sát, ngày quyết toán, vị thế đã đóng | … | … | … |
| PnL giá, phí, spread/trượt đã nằm trong giá, funding, chi phí vận hành | … | … | … |
| USDT ròng mỗi ngày và lũy kế, cận dưới sau điều chỉnh số lần thử | … | … | … |
| Lợi suất trên vốn, drawdown theo giá mở, CVaR, ngày xấu nhất, thời gian hồi phục | … | … | … |
| Số lần quay vòng vốn, tiền khả dụng, lệnh từ chối, tỷ trọng đóng góp của 5 mã lớn nhất | … | … | … |
| Cộng 6/12 điểm cơ bản, trễ tăng, độ sâu giảm, kịch bản lỗi | … | … | … |
| Quyết định, lý do, điều kiện xem xét lại, cách quay lui | … | … | … |

Nếu không phương án nào đạt sau số lần thử đã đăng ký, **bàn giao kết luận dừng** hoặc giữ công cụ thu thập dữ liệu với chi phí giới hạn. Không kéo dài tìm kiếm cho đến khi tình cờ có kết quả dương.

---

## Phụ lục · Mã tái hiện C1–C8 trong cùng một tệp

Chạy khối Python sau trong thư mục gốc checkout của mốc kiểm tra, với các phụ thuộc đã cài và cấu hình test sạch. Có thể lưu tạm đoạn này ở gốc checkout rồi chạy bằng Python. Không dùng `.env` hoặc DB đang vận hành. Script dùng dữ liệu nhân tạo, không cần khóa sàn. Mục đích là **ghi nhận hành vi trước khi sửa**. Sau khi sửa, chuyển từng trường hợp thành test riêng có kỳ vọng mới ở mục 5. C4 chèn trực tiếp hai quyết định để cô lập lỗi hạch toán. C7 cố ý bỏ metadata hợp đồng để đo riêng hình học giá trên phiên bản cũ. Khi đã chặn thiếu metadata, cấp quy tắc tổng hợp hợp lệ và lượng chia hết ở ca C7, không nới cổng dữ liệu.

| Ca | Dấu hiệu ở SHA đã đọc |
|---|---|
| C1 | Cùng trung bình +0,30%, cùng `GO`, danh mục −10,2635% hoặc +18,6805%. Một cửa sổ được chấm vẫn có thể `GO` |
| C2 | Thay giá tương lai, lookback từ 40 thành 20 với tsmom và từ 60 thành 20 với tsmom_vol |
| C3 | Giá giữa bị thiếu tạo chuỗi `[0.0, 0.0]` |
| C4 | Một kỳ vẫn settled dù thiếu giá thoát. Cùng ID đổi chi phí làm kết quả đổi |
| C5 | Thiếu giờ 16 vẫn trả 0,0002 |
| C6 | Tỷ lệ 0 bị đổi thành 0,5. Vị thế 0,3 bước 0,1. Lệnh từ chối vẫn có kết quả tracker. Vắng metadata và kích thước báo giá vẫn phân bổ 44 USDT |
| C7 | Ba cột phần trăm là L, B, W. Cột cuối là xác suất hòa vốn dưới dạng số thập phân khi q bằng 0,5 |
| C8 | Hai mã cùng tăng, tổng tỷ trọng 1,047619 và turnover 0,047619. Khi thiếu BTC, kết quả của bộ lọc BTC bằng kết quả không lọc |

```python
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from config import LEARNING, TRADE_LIFECYCLE
from learning.backtest import CostModel, evaluate_probability_signals
from learning.robustness import walk_forward_stability
from learning.research_report import evaluate_go_no_go
from learning.rule_portfolio import evaluate_rules, Costs, simulate
from learning.trend_research import evaluate_trend_rules, apply_band, trend_weights
from learning.rule_paper import RulePaperTrial, TrialSpec
from learning.store import LearningStore
from learning._store_datasets import realized_funding_between
from learning.paper_trade_tracker import PaperTradeTracker
from learning._portfolio_reporting import snapshot

D, H, T = 86_400_000, 3_600_000, 1_735_689_600_000

def cohort(start, offset=0, draws=0):
    rows = []
    for day in range(20):
        for j in range(10):
            side = 1 if (day+j) % 2 == 0 else -1
            r = side * (-0.4 if j < 4 else 1.)
            rows.append(dict(event_time_ms=(start+day)*D, symbol=f"S{(j+offset)%10}",
                holding_hours=1., label=int(r>0), realized_return_pct=r,
                realized_funding_rate_sum_long=0., probability=.6 if side>0 else .4))
    df = pd.DataFrame(rows)
    econ = evaluate_probability_signals(df, df.probability, long_threshold=.58,
        short_threshold=.42, cost_model=CostModel(5,2,1), horizon_hours=1.,
        max_open_positions=4, robustness_draws=draws)
    return dict(auc=roc_auc_score(df.label, df.probability), economic=econ)

for offset, empty in [(0,False), (6,False), (0,True)]:
    test = cohort(20200, offset, 1000)
    folds = [cohort(20000+50*i, offset) for i in range(3)]
    if empty:
        folds[1:] = [{},{}]
    wf = walk_forward_stability(folds)
    gate = evaluate_go_no_go(dict(candidate=test, walk_forward=dict(stability=wf)))
    econ = test["economic"]
    port = econ["portfolio_metrics"]
    print("C1", offset, wf["scored_folds"], gate["verdict"],
          econ["metrics"]["average_net_return_pct"], port["accepted_trades"],
          port["skipped_by_capacity"], port["cumulative_return_pct"])

idx = T + np.arange(180)*D
base = 100*np.exp(np.cumsum(np.random.default_rng(6).normal(0,.02,180)))
for ratio in [.95, 1.05]:
    prices = base.copy()
    prices[140] = base[139]*ratio
    close = pd.DataFrame({"A":prices}, index=idx)
    report = evaluate_rules(close, close*0, split_ms=int(idx[140]), bar_ms=D,
        grid={"tsmom":[{"lookback":n} for n in (5,10,20,40,60)]})
    print("C2", ratio, report["families"]["tsmom"]["chosen_params"])
    trend = evaluate_trend_rules(close, close*0, split_ms=int(idx[140]),bar_ms=D,
        grid={"tsmom_vol":[{"lookback":n} for n in (20,60,120)]})
    print("C2 trend", ratio, trend["families"]["tsmom_vol"]["chosen_params"])
two = pd.DataFrame({"A":[100.,110.,110.],"B":[100.,110.,110.]}, index=idx[:3])
target = pd.DataFrame(.5,index=two.index,columns=two.columns)
held = apply_band(target, target*2, two, .2)
results = simulate(held, two, two*0, Costs(5,2))
print("C8", held.iloc[1].to_dict(), held.iloc[1].sum(), results["turnover"].iloc[1])
cfg = dict(lookback=20,allow_short=False)
plain = trend_weights("tsmom_vol",cfg,close,close*0)
flt = trend_weights("tsmom_vol",dict(**cfg,btc_sma=200),close,close*0)
print("C8 BTC",plain.equals(flt), float(flt.abs().max().iloc[0]))
for middle in [90., None]:
    close = pd.DataFrame({"A":[100.,middle,80.],"B":[100.]*3}, index=idx[:3])
    w = pd.DataFrame({"A":1., "B":0.}, index=idx[:3])
    print("C3", middle, simulate(w, close, w*0, Costs(5,2))["net"].tolist())

with TemporaryDirectory() as tmp:
    db = LearningStore(str(Path(tmp)/"trial.db"))
    spec = TrialSpec("T1","tsmom",{"lookback":20},["A"])
    trial = RulePaperTrial(db,spec,costs=Costs(5,2))
    with db._connect() as c:
        c.executemany("INSERT INTO rule_paper_decisions VALUES (?,?,?,?,?,?,?)", [
            ("T1",T,"A",1.,100.,T+D,T+D), ("T1",T+D,"A",0.,None,None,T+2*D)])
    for costs in [Costs(5,2),Costs(10,4)]:
        a = RulePaperTrial(db,spec,costs=costs).report(now_ms=T+2*D)["forward"]
        print("C4", a["periods_settled"], a["total_return_pct"])
    symbol = "AAA/USDT:USDT"
    db.append_funding_rates("binance",symbol,[
        {"funding_time_ms":T+h*H,"funding_rate":.0001} for h in (8,24)])
    print("C5",realized_funding_between(db,"binance",symbol,T,T+25*H,8.))

def scalp(frac=.5, minimum=5., entry=100., extra=0, path="be", side="LONG",
          delay=720000, inspect=False):
    with TemporaryDirectory() as tmp:
        db = LearningStore(str(Path(tmp)/"paper.db"))
        tr = PaperTradeTracker(db,
            policy=replace(TRADE_LIFECYCLE,partial_tp_fraction=frac),
            learning_config=replace(LEARNING,fee_bps_per_side=5.,
                slippage_bps_per_side=2.+extra/2, funding_bps_per_8h=1.))
        s = "AAA/USDT:USDT"
        d = 1 if side=="LONG" else -1
        now = 1_900_000_000_000 // 900000 * 900000
        lo,hi = (99.9375,100.025) if d==1 else (99.975,100.0625)
        stop,tp1,tp2 = 100-.2*d,100+.24*d,100+.384*d
        plan = Obj(side=side,entry=100.,entry_low=lo,entry_high=hi,stop_loss=stop,
            take_profit=tp1,take_profit_2=tp2,risk_reward=1.2,basis="synthetic")
        sig = Obj(symbol=s,ripple_confirmed=True,confluence_factors=[],trade_plan=plan)
        rules = dict(contract_size=1,quantity_step=.1,min_quantity=.1,
                     price_tick=.001,min_notional=minimum)
        uni = None if minimum is None else {s:Obj(execution_rules=rules,max_leverage=20,ohlcv={})}
        tr.register_scalp_setups(exchange="binance",scalp_signals=[sig],universe=uni,
            ta_by_symbol={s:Obj(as_of_ms=now)},now_ms=now+delay)
        seq = [entry,stop] if path=="sl" else [entry,tp1,entry if path=="be" else tp2]
        for i,x in enumerate(seq,1):
            bid = x-.01 if (i==1)==(d==1) else x
            t = now+delay+i*1000
            q = dict(event_ms=t,received_ms=t,update_id=i,bid=round(bid,6),ask=round(bid+.01,6))
            if minimum is not None:
                q.update(ask_qty=30.1,bid_qty=30.1)
            elif not inspect:
                q.update(ask_qty=1000.,bid_qty=1000.)
            tr.update_with_live_prices({s:q},now_ms=t)
            with db._connect() as c:
                trade = c.execute("SELECT status,partial_tp_fraction,cost_r,"
                    "created_at_ms-signal_time_ms FROM paper_trades").fetchone()
                pos = c.execute("SELECT allocation_status,filled_contracts,notional_usdt,"
                    "net_pnl_usdt FROM paper_portfolio_positions").fetchone()
            if inspect:
                snap = snapshot(tr.portfolio,now_ms=t)
                print("C6",frac,minimum,i,tuple(trade),tuple(pos) if pos else None,
                      snap["equity_usdt"])
        return 100*pos[3]/pos[2] if pos and pos[0]=="CLOSED" else None

for f,m in [(.5,5.),(0.,5.),(.5,50.),(.5,None)]:
    scalp(frac=f,minimum=m,inspect=True)
for side in ("LONG","SHORT"):
    for delta,extra in [(-.06,0),(0.,0),(.02,0),(0.,6),(0.,12)]:
        fill = 100+delta*(1 if side=="LONG" else -1)
        a,b,c = [scalp(minimum=None,entry=fill,extra=extra,path=k,side=side,delay=0)
                 for k in ("sl","be","tp2")]
        if None not in (a,b,c):
            print("C7",side,fill,extra,a,b,c,-a/((b+c)/2-a))
        else:
            print("C7",side,fill,extra,"blocked",a,b,c)
```

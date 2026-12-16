# Phân loại mục tiêu nên tập trung (target-focus-v1)

[Mục lục tài liệu](README.md) · [R:R ròng tối thiểu](RR_GUARD.md)

Báo cáo này trả lời câu hỏi: coin nào, chiều lệnh nào, điều kiện thị trường nào đang thực sự đem lại lợi nhuận sau chi phí, và nhóm nào nên bỏ qua. Báo cáo chỉ đề xuất. Nó không sửa scanner, cổng lọc hay khối lượng lệnh.

```powershell
python learning_cli.py target-focus --summary
python learning_cli.py target-focus --since-days 60 --output target-focus.json
```

## Đơn vị đo: R ròng mỗi tín hiệu

Mỗi tín hiệu đã đăng ký được tính là 0R nếu không khớp, hoặc bằng R ròng sau phí nếu đã khớp và thoát. Trung bình con số này gộp cả hai câu hỏi "có khớp không" và "khớp rồi lãi bao nhiêu", đúng với cách một chiến lược kiếm tiền trên mỗi cơ hội. Lệnh còn mở và lệnh DCA cũ bị loại.

## Các kỹ thuật được dùng

| Kỹ thuật | Vì sao cần |
| --- | --- |
| Chia nhóm theo nhiều chiều: coin, chiều lệnh, loại chiến lược, hạng setup, chế độ thị trường, xu hướng, biến động, chiều lệnh × xu hướng, phiên UTC, ATR% | Lợi thế thường chỉ tồn tại trong một vài điều kiện, ví dụ LONG khi xu hướng tăng |
| Sai số chuẩn theo cụm ngày UTC | Các lệnh cùng ngày chịu chung một biến động thị trường. Coi chúng là độc lập sẽ đánh giá quá cao độ chắc chắn |
| Co rút Bayes thực nghiệm về trung bình chung | Nhóm ít mẫu hoặc nhiều nhiễu bị kéo về mức chung, tránh tin vào vài lệnh may mắn |
| Kiểm soát tỉ lệ phát hiện sai (Benjamini-Hochberg) | So hàng chục nhóm cùng lúc chắc chắn sẽ có vài nhóm trông tốt do ngẫu nhiên |
| Ổn định theo thời gian: hai nửa chia theo thứ tự thời gian đều phải dương | Lợi thế chỉ xuất hiện ở một giai đoạn thường không lặp lại |
| Ngưỡng mẫu tối thiểu (mặc định 30 tín hiệu và 5 ngày UTC) | Dưới ngưỡng này, báo cáo không kết luận |
| R:R thực tế trong nhóm: `payoff_ratio`, `wins_below_min_net_rr` | Cho biết nhóm thắng nhờ tỉ lệ thắng hay nhờ lãi lớn, và có lệnh thắng nào dưới chuẩn R:R không |

## Cách đọc phân loại

| Nhãn | Điều kiện | Nên làm |
| --- | --- | --- |
| `focus` | Cận dưới sau co rút > 0, q-value ≤ `--fdr`, hai nửa thời gian đều dương | Ưu tiên theo dõi; kiểm chứng tiếp bằng forward trial hoặc bộ tối ưu WAVE trước khi tăng phân bổ |
| `avoid` | Cận trên sau co rút < 0 | Cân nhắc bỏ khỏi danh sách quét, hoặc tìm nguyên nhân (phí cao, spread rộng, ngược xu hướng) |
| `watch` | Chưa đủ bằng chứng theo hướng nào | Thu thêm dữ liệu |
| `insufficient` | Dưới ngưỡng mẫu, hoặc kết quả không có biến động (ví dụ chưa từng khớp) | Không kết luận |
| `population` | Chiều chỉ có một giá trị, nên nhóm chính là toàn bộ dữ liệu | Không áp dụng |

Một nhóm có thể xuất hiện ở nhiều chiều. Ví dụ "LONG" và "LONG khi xu hướng tăng" cùng là `focus` thường có nghĩa là lợi thế nằm ở chiều xu hướng, không riêng ở chiều lệnh.

## Kỹ thuật nên bổ sung tiếp

Các kỹ thuật sau cần thêm dữ liệu hoặc thêm thời gian kiểm chứng, nên chưa có trong báo cáo:

1. **Gom cụm theo tương quan.** Coin đi cùng BTC nên được xem như một nhóm rủi ro, để danh sách `focus` không chứa năm coin thực chất là cùng một lệnh.
2. **Nhận diện chế độ thị trường bằng mô hình trạng thái ẩn (HMM)** trên lợi suất và biến động, thay cho ngưỡng cố định.
3. **Phân bổ sự chú ý bằng Thompson sampling** trong tài khoản paper: nhóm có bằng chứng tốt nhận nhiều lượt theo dõi hơn, nhưng nhóm khác vẫn được thử để không bỏ lỡ thay đổi.
4. **Deflated Sharpe ratio và xác suất overfit backtest (PBO, theo phương pháp CSCV)** khi so nhiều phiên bản chiến lược, để biết kết quả tốt nhất có vượt mức mong đợi do thử nhiều lần không.
5. **Xếp hạng lại theo walk-forward:** tính lại danh sách theo từng tháng và chỉ đánh giá trên tháng kế tiếp.

## Giới hạn

- Kết quả phụ thuộc vào policy lúc đăng ký lệnh. Khi so sánh trước và sau rr-guard-v1, lọc theo `policy_version` bằng `rr-audit`, hoặc chạy `target-focus --since-days` chỉ trên giai đoạn sau khi đổi.
- Dữ liệu paper không tái hiện hàng chờ lệnh và độ trễ thực. Danh sách `focus` không phải bằng chứng có lãi khi giao dịch thật.

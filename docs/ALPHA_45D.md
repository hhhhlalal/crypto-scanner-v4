# Alpha.45D · Phép thử phản ví dụ ngoại tuyến

**Chỉ dùng để phát triển.** Toàn bộ dữ liệu do chương trình sinh. Không đọc sổ PAPER, không dùng dữ liệu G0 và không cấp phép chạy G3. Các ngưỡng bên dưới thuộc ca hồi quy của [kế hoạch Alpha.41–46](ALPHA_41_46_PLAN.md). Chưa chốt phương pháp kiểm định, thời hạn hay biên kinh tế cho một ứng viên thật.

## Chạy lại

Từ thư mục gốc với các gói trong `requirements.txt` và pytest.

```bash
python -m research.alpha45.diagnostics --paths 2048
python -m pytest -q tests/test_alpha45_diagnostics.py
```

Chương trình in JSON ra màn hình. Số đường mỗi ô nằm trong khoảng 1–100.000. Hàm `diagnostic_report` cũng nhận hai seed nguyên không dấu 32 bit khác nhau. Hai lượt thử `calibration` và `verification` dùng seed mặc định 450701 và 450702. Mỗi luồng NumPy PCG64 nhận bộ ba gồm seed, số ngày và chỉ số bộ sinh. Mỗi đợt tối đa 512 đường. Ngưỡng cũ giữ nguyên ở cả hai lượt. Hai lượt đã được xem và chỉ có giá trị phát triển.

## 1. Bác sai khi hiếm lỗ

Với 84 và 175 ngày, chia thành các lô 7 ngày liền nhau. So trung bình các lô với ngưỡng nhân sai số chuẩn tính bằng độ lệch chuẩn mẫu của các trung bình lô chia căn bậc hai số lô. Chỉ bác khi lớn hơn nghiêm ngặt. Nếu sai số chuẩn không quá 10⁻¹² thì ghi chưa kết luận và giữ đường trong mẫu số.

Mỗi ngày nhận +1 hoặc −19, xác suất lỗ biên 5%. Trong ca phụ thuộc, ngày tiếp theo sao chép trạng thái trước với xác suất 60%, còn lại rút mới. Xác suất lỗ sau ngày thắng là 2%, sau ngày lỗ là 62%. Kỳ vọng mỗi ngày bằng 0. Hàm `rare_tail` đếm trọng số nguyên theo trạng thái cuối, tổng số ngày lỗ và tổng bình phương số ngày lỗ theo lô. Mẫu số cho cả bác sai và chưa kết luận là 100 mũ số ngày.

| Ngày | Ngưỡng lịch sử | Bác sai độc lập | Bác sai khi sao chép 60% | Chưa kết luận khi sao chép 60% |
| ---: | ---: | ---: | ---: | ---: |
| 84 | 2,987 | 5,9471% | 12,2506% | 17,7618% |
| 175 | 3,375 | 2,0844% | 8,6134% | 2,8253% |

Cả hai ngưỡng đều vi phạm mục tiêu 5% ở mô hình phụ thuộc cho thống kê đơn này. Không thể gán những tỷ lệ đó cho quyết định chung, cho phiên bản v1 hoặc cho một chiến lược thực.

Ba mô hình Monte Carlo bổ sung cũng có kỳ vọng trung bình toàn kỳ bằng 0.

- `sparse` nhận 0, +1, −19 với xác suất 80%, 19%, 1%.
- `copy60_win_noise` cộng nhiễu chuẩn độc lập độ lệch chuẩn 0,02 vào từng ngày thắng, kể cả khi sao chép trạng thái.
- `regime` dùng k = floor(2T/3) ngày đầu có trung bình 0,15 và độ lệch chuẩn 0,2. Các ngày sau có trung bình −0,15k/(T−k) và độ lệch chuẩn 2.

## 2. Mô hình ghép cặp thu nhỏ

Các sổ A, C và B là ví dụ toán học với cùng nguồn biến ngẫu nhiên. Trong từng lượt và thời hạn, cả sáu trường hợp dùng chung ngày hoạt động, cờ thay đổi hành động và biến nhiễu. Mỗi ngày độc lập theo thời gian. Xác suất hoạt động là 80% ở cơ sở và 60% ở stress. Mỗi ngày hoạt động có lần lượt 4 hoặc 3 quyết toán trên mỗi sổ. Tập ngày stress nằm trong tập ngày cơ sở. Xác suất thay đổi hành động vô điều kiện là 20% ở mỗi kịch bản.

Trừ chi phí chung 0,010 USDT mỗi ngày trên từng sổ và phần riêng của C, B lần lượt là 0,003 và 0,001 USDT, kể cả ngày nghỉ. Các kỳ vọng sau chi phí tính theo USDT/ngày lịch. Trường `paired_expectations_usdt_per_day` cho biết giá trị thật của từng mô hình.

| Mô hình | E[C] | E[C−A] | E[C−B] |
| --- | ---: | ---: | ---: |
| absolute_null | 0 | 0,015 | 0,010 |
| A_margin_null | 0,020 | 0,005 | 0,010 |
| B_margin_null | 0,020 | 0,015 | 0 |
| alternative | 0,020 | 0,015 | 0,010 |
| stress_A_null | 0,020 | 0,015 ở cơ sở và 0,005 ở stress | 0,010 |
| all_null | 0 | 0,005 | 0 |

Hai trường hợp cuối bổ sung cho lưới mẫu vòng 1. Với `stress_A_null`, cơ sở giữ nguyên đối thuyết và stress nằm đúng biên hơn A. Với `all_null`, cả ba thành phần nằm trên các biên tương ứng trong cả hai kịch bản.

Đối với từng kịch bản, thống kê dùng các chuỗi C, C−A−0,005 và C−B. `joint_statistics` đếm đường vượt đồng thời cả sáu phép so. `joint_with_counts` yêu cầu thêm ít nhất 200 quyết toán và 30 ngày có quyết toán ở mỗi sổ trong mỗi kịch bản. `insufficient_counts` và `any_inconclusive` có thể cùng xuất hiện. Chia mỗi số đếm cho `paths_per_cell`, không loại đường bị thiếu mẫu.

Trong mô hình này, điều kiện số lượng tương đương có ít nhất 67 ngày hoạt động dưới stress. Hàm `count_ceiling` tính tổng xác suất nhị thức từ 67 đến T với p = 0,6. Đây là trần xác suất đạt mọi điều kiện, khoảng 0,009393% ở 84 ngày và 99,99999977% ở 175 ngày. Trần gần 100% vẫn có thể đi kèm công suất rất thấp.

## 3. Cách đọc và giới hạn

Báo cáo gồm 264 số đếm Monte Carlo. Với M số đếm và n đường mỗi ô, bán kính Hoeffding đồng thời 95% là `min(1, sqrt(log(2M/0.05)/(2n)))`. Lấy tỷ lệ quan sát cộng và trừ `simultaneous_radius_95`, chặn trong [0,1]. Cách cộng xác suất sai số qua các ô cho phép ô dùng chung số ngẫu nhiên. Từng ô cần các đường độc lập. Khoảng này chỉ đo nhiễu Monte Carlo cho một lần chạy đã định trước. Không diễn giải nó như mức bác sai của kiểm định kinh tế hoặc bảo đảm cho nhiều lần đổi thiết kế.

Ví dụ chạy `--paths 100000` với NumPy 2.2.6, hai seed mặc định, lượt `verification` có bán kính chung khoảng 0,6806 điểm phần trăm. Với 2.048 đường mặc định, bán kính là 4,76 điểm phần trăm. Mục tiêu minh họa 1 điểm phần trăm cần ít nhất 46.325 đường mỗi ô với lưới này. Trường `illustrative_precision.enough_paths` chỉ so ngân sách với mục tiêu độ chính xác Monte Carlo.

| Ngày | Bác sai sparse | Bác sai copy60_win_noise | alternative qua 6 phép so | Qua thêm số lượng |
| ---: | ---: | ---: | ---: | ---: |
| 84 | 41.403 | 29.826 | 2.722 | 2 |
| 175 | 17.304 | 12.669 | 10.752 | 10.752 |

Mỗi ô trên có mẫu số 100.000. Mô hình thu nhỏ chưa phát lại khớp lệnh dưới stress, đo drawdown, CVaR hay đối soát sổ. Không trộn mô hình này với luồng mô phỏng thực thi ở 45C. Vẫn cần chốt miền bắt buộc, sai số và công suất chung, lưu lịch sử lần thử, khóa dữ liệu, chương trình và xác minh độc lập trước khi đánh giá G2. Kết quả luôn là `synthetic_diagnostic_only`.

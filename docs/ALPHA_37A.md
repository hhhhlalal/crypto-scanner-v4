# Alpha.37A · Kiểm tra báo cáo PAPER và quản trị chính sách

[Theo dõi lộ trình](ALPHA_37_40_PLAN.md) · [Mốc Alpha.36](https://github.com/hhhhlalal/crypto-scanner-v4/commit/44e90b2711a65f7bbe29a6cf4c655e5bd4c17171)

Giai đoạn này sửa báo cáo và quản trị trên dữ liệu nghiên cứu. Giữ nguyên công thức chọn lệnh, hoạt động kiểm tra vốn SCALP, ngưỡng R:R, SL và TP của tài khoản PAPER. Chưa chọn biến thể mới.

## 01–02 · Tái tạo báo cáo từ các bảng ẩn danh

Từ thư mục gốc, thay đường dẫn cuối bằng thư mục chứa các CSV B1, C1, D1, E1, H1 của đợt đối chiếu. Lệnh chỉ đọc nhóm tệp này và xuất JSON ra stdout. Giữ dữ liệu ngoài Git.

```bash
python -m learning.evaluation.paper_export_audit --reference docs/benchmarks/alpha36-paper.json /path/to/ANONYMIZED_RESULTS
```

Bỏ `--reference` cùng tên tệp đối chứng để kiểm tra một bản xuất khác có cùng định dạng WAVE 15m. Tùy chọn đối chứng yêu cầu đúng [mã băm và các tổng đã khóa](benchmarks/alpha36-paper.json). Khác bất kỳ tệp nào thì lệnh trả mã lỗi. Bản chụp lúc 08:46:59 UTC ngày 20/12/2026 cho các kết quả sau.

| Phép đo | Kết quả cần tái lập |
|---|---|
| C1 trong cửa sổ đăng ký theo giờ quyết định | 38 đăng ký, 26 ở lần xét đầu, 12 ở lần sau |
| E3, chi phí tại quyết định, đồng hồ C2 | 624 cơ hội có dữ liệu, 473 qua cổng, B trừ A bằng +0,00965664R/cơ hội |
| D1 và H1, nhóm A36 | 3 WAVE đã khớp, 2 đã đóng, 1 còn mở. Tổng đã đóng +1,015112R và +0,453740 USDT |
| K2 trên các giai đoạn | 45 lệnh đã đóng có chi phí trước quyết định |
| Giờ khớp lưu trong bản xuất cũ | 3 nhánh nghiên cứu đều sớm một nến so với A trên 20/20 cặp. Mỗi cặp số trong `legacy_clock` là số cặp đối chiếu và số cặp sớm một nến. |

- E3 lấy tập ID gốc trước khi ghép. Một lần từ chối chung tại cổng hoặc không khớp đã xác minh có lợi ích bằng 0 trên mỗi cơ hội. Nếu thiếu kết quả, có lệnh chưa kết thúc hoặc dữ liệu mâu thuẫn, kiểm tra `unresolved_ids`. Khi đó chỉ số trung bình trên toàn tập để trống. Không trộn hai đồng hồ hoặc các nguồn chi phí.
- Mọi khoảng 90% trong báo cáo đều dùng lấy mẫu lại theo khối UTC, 5.000 lượt với hạt giống 11. Ở B−A theo ngày chỉ có 3 khối và khoảng chứa 0. Chưa có cơ sở để bỏ cổng R:R.
- Đối chiếu trạng thái, giờ thoát, R và sổ tiền riêng. Trạng thái OPEN có thể chứa phí tạm tính. K2 chỉ dùng ba điểm giá đã biết khi ra quyết định. Tác động giải phóng vốn cần kiểm bằng sổ riêng ở Alpha.38.
- Script ngoài repo từng truyền giờ mở khi mô phỏng khớp tại giá đóng. Dùng `simulate_confirmed_close` trong [bộ đối chiếu](../learning/evaluation/paper_export_audit.py) cho đường mô phỏng này. Hàm dùng chung đồng hồ với engine nến. Lệnh mô phỏng ở giá mở nến kế tiếp và SCALP theo báo giá vẫn có đồng hồ riêng. Không dịch hàng loạt mốc cũ. Các CSV thiếu chuỗi nến, báo giá và sổ đầy đủ để phát lại từng quyết định gốc.

## 03 · Kiểm tra quản trị và học tự động

Chỉ chạy các lệnh có ghi dữ liệu trên bản sao SQLite nhất quán. Dùng đúng cấu hình nguồn, đặt `LEARNING_DB_PATH` tới bản sao và tắt tự nâng cấp. Cấu hình mới mặc định `LEARNING_AUTO_PROMOTE=false`. Máy có biến môi trường đặt rõ `true` vẫn dùng giá trị đó. Kiểm tra trước khi vận hành. Tham số này điều khiển mô hình hướng trong lịch huấn luyện. Khi huấn luyện thủ công để nghiên cứu, dùng `train --candidate-only`.

```bash
python learning_cli.py training-jobs --limit 7
python learning_cli.py policy-status
python learning_cli.py policy-evaluate
python learning_cli.py policy-evaluate
python learning_cli.py policy-status
```

- `policy-evaluate` khởi tạo hoặc cập nhật sổ bóng. Khi chưa đăng ký ứng viên, `idle` cùng 0 cặp là bình thường. Khi chạy lại cùng đầu vào, kiểm tra khóa, champion, epoch và số cặp giữ nguyên. Không tự đăng ký, thăng hạng hay cấp vốn.
- Mỗi chiến lược và cấu hình nguồn dùng khóa `gov-v2-…` riêng. Ngưỡng R:R, độ rộng WAVE, quy tắc chốt từng phần và phiên bản engine tham gia nhận diện. Bảng lịch sử cũ giữ nguyên. Lệnh được truy vấn theo `strategy_version` và `policy_version` gốc, kể từ lúc bắt đầu thử nghiệm. Sau nâng cấp cần đánh giá lại và đăng ký thủ công nếu muốn khởi động thử nghiệm mới. Không kế thừa bằng chứng của thử nghiệm cũ.
- Replay v2 giữ giới hạn thời điểm đủ điều kiện WAVE và ngưỡng chốt thực tế ghi khi đăng ký. Thiếu ngưỡng thích ứng thì cặp chưa đủ bằng chứng. Bộ phát lại này mô phỏng trên các kế hoạch đã đăng ký và không thể tái hiện các cơ hội bị loại trước đó.
- Mỗi mục `jobs[].diagnostics` tách trạng thái và nguyên nhân của mô hình hướng, nhãn phụ, mô hình kinh tế, tác vụ tạo mẫu và sổ chính sách. `not_recorded` nghĩa là lịch sử thiếu thông tin. Bản xuất ngày 20/12 thiếu JSON của 7 tác vụ đã bỏ qua. Tránh suy đoán lý do từ cấu hình hiện tại.
- `training_inputs` báo số nhãn và giới hạn khi bảo trì. `prediction_sources` là số điểm có xác suất ML và số điểm chỉ dùng quy tắc ở vòng gần nhất. Dashboard báo riêng mô hình chưa nạp và lỗi quản trị.

## Nghiệm thu và quay lui

Chạy các kiểm thử Python và JavaScript trong [CI](../.github/workflows/ci.yml). Trước khi triển khai, hoàn thành kiểm tra Alpha.37B theo từng ID, số dư và độ trễ. Khi cần quay lui, dừng phiên thử và chuyển về mã cũ. Giữ các bản ghi mới và đối soát dữ liệu trước khi chạy lại. Tránh ghi đè SQLite bằng bản sao cũ. Chưa triển khai trên VPS.

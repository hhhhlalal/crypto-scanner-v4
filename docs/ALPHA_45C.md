# Alpha.45C · Phát lại cơ hội mô phỏng theo cặp

**Chỉ kiểm tra cơ chế ngoại tuyến.** Sáu sổ giả nhận cùng một chuỗi tín hiệu và báo giá. Phép thử giúp phát hiện lỗi ghép cặp, dùng thông tin tương lai, tính phí hai lần hoặc bỏ qua ảnh hưởng của vị thế trước. Kết quả mang nhãn `synthetic_execution_only` và `use_for_inference=false`. Không đọc dữ liệu máy quét, ghi vào PAPER, mở kỳ hay quyết định thay chính sách.

## Chạy lại

```bash
python -m research.alpha45.simulation --seed 450031 --days 84 --pattern clustered
python -m pytest -q tests/test_alpha45_simulation.py
```

CLI nhận từ 1 đến 366 ngày giả, chỉ in số quyết toán theo sổ, số lần từ chối theo lý do gộp cả ba sổ trong từng kịch bản và số cơ hội ngoài hạn. Ví dụ trên Python 3.12 với lệnh đầu, A/C/B lần lượt có 1.058/379/726 quyết toán ở cơ sở và 884/315/606 khi chịu stress. Đây là số đếm từ một đường giả lập. Khi so sánh, giữ cùng mã nguồn, phiên bản Python, seed, số ngày và kiểu sinh.

## Cơ hội và thứ tự thời gian

- Hàm `market` dùng bộ sinh ngẫu nhiên cục bộ để tạo toàn bộ chuỗi một lần. Một ngày UTC có 96 mốc 15 phút, bắt đầu từ 01/01/2031. Mỗi mốc có nhiều nhất một tín hiệu, mã cơ hội là `o` ghép số thứ tự mốc. Mốc khuyết, trùng, đảo thứ tự hoặc giá và độ sâu không hợp lệ làm hỏng phép thử.
- `normal` tạo biến động đối xứng, `flat` giữ nguyên giá, `quiet` không có hành động và `sparse` chỉ cho phát tín hiệu với xác suất 20% mỗi ngày. `rare` tạo bước −285 với xác suất 5% và +15 trong phần còn lại. `clustered` thêm xác suất 60% lặp bước trước. `regime` thay đổi cả xu hướng và độ phân tán ở giữa kỳ.
- Seed là số nguyên từ 0 đến 2³²−1. Cả chuỗi tự tạo và chuỗi truyền trực tiếp phải tuân thủ miền giá. Sáu mã giả dùng chung một chỉ số giá bị giới hạn trong khoảng 2.500–10.000 milli-USDT mỗi lô. Mức 0, 1, 2 của tín hiệu đã biết tại mốc quyết định. Sổ A nhận mọi mức, B nhận từ 1, C chỉ nhận mức 2. Đây là ba quy tắc nhân tạo để tạo chênh lệch hành động. Chữ A trong mô phỏng không tái tạo chiến lược A trên máy quét.
- `replay` không lấy mẫu lại. Mỗi sổ xử lý funding cho vị thế có từ trước, thoát khi đến hạn hoặc vượt biên, rồi xét cấp vốn theo báo giá hiện tại. Cả hai kịch bản dừng nhận cơ hội trong sáu mốc cuối để còn đủ thời gian quyết toán. Danh sách `outside_admission` giữ các mã bị loại đó.

## Chi phí và cạnh tranh vốn

| Thông số giả lập | Cơ sở | Stress |
| --- | ---: | ---: |
| Mốc xét sau quyết định ở i | i + 1 | i + 2 |
| Độ sâu tại mốc xét | 100% | 50% |
| Phí mỗi chiều | 5 bps | 6 bps |
| Trượt giá bất lợi mỗi chiều | 2 bps | 4 bps |

Mỗi sổ bắt đầu với 100 USDT. Các phép tính dùng số nguyên milli-USDT. Mỗi ngày trừ 10 đơn vị chi phí chung và thêm 0, 3, 1 đơn vị tương ứng cho A, C, B. Phí theo giá đã trượt, trượt giá tách khỏi chênh lệch giá giữa hai mốc. Làm tròn lên phí, độ lớn trượt giá và giá trị tuyệt đối của funding. Funding dương khiến LONG trả và SHORT nhận, funding âm đảo chiều.

Kích thước là số lô nguyên phù hợp với tất cả giới hạn. Giả định đòn bẩy 10 lần, dự phòng rủi ro 4,5% giá vào mỗi lô, trần mỗi vị thế 1% vốn rủi ro, 2,2% vốn ký quỹ và 1% độ sâu. Mô phỏng dùng trần danh mục riêng 1,5% rủi ro và 3,3% ký quỹ để tạo cạnh tranh, mỗi cặp mã cùng nhóm chỉ được giữ một vị thế. Phần lỗ chưa chốt làm giảm vốn khả dụng. Lãi chưa chốt chưa dùng để cấp vốn. Thoát theo báo giá quan sát khi giá đi ngược 4%, thuận 8% hoặc đã qua bốn mốc. Khoảng nhảy giá có thể làm lỗ vượt dự phòng.

## Đọc dữ liệu và giới hạn

Hàm `replay` trả về lịch chi phí chung `calendar` và hai kết quả `scenarios.base`, `scenarios.stress`. Trong mỗi kết quả, `allocations` lưu vị thế trước khi xét, số lô và lý do từ chối hoặc giới hạn ràng buộc. `settlements` lưu từng quyết toán trước chi phí vận hành. Cộng các quyết toán từng sổ với 100.000 milli-USDT rồi trừ chi phí lịch một lần để đối chiếu `balances_milli`. Đối chiếu riêng từng kịch bản.

Chưa mô hình hóa sổ lệnh thật, khớp từng phần, dữ liệu nến đến muộn, thanh lý hay chính sách K2/K3/K9. Biên giá, điều kiện cấp vốn và trạng thái sau giao dịch làm thay đổi phân phối tiền. Các kịch bản này chưa có nhãn kỳ vọng tiền đã chứng minh để đo sai số bác bỏ hay công suất. Cần dữ liệu độc lập và phê duyệt riêng theo [kế hoạch Alpha.41–46](ALPHA_41_46_PLAN.md).

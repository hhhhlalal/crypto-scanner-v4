# Kiểm định WAVE trên giao dịch giấy

Bản này dùng dữ liệu nến WAVE đã đăng ký. Mục tiêu là tìm sai lệch giữa kết quả ghi nhận và kết quả phát lại, rồi thử từng thay đổi trên cùng cơ hội. Mọi nhánh thử nghiệm chạy ngoài vòng giao dịch. Các ngưỡng A/B đang dùng, chính sách SCALP, giới hạn vốn, số lần vào lệnh và quyền truy cập sàn đều giữ nguyên.

## Chạy nhanh

Tại thư mục gốc đã cài phụ thuộc, kiểm tra bộ mô phỏng bằng dữ liệu tự tạo.

```bash
python scripts/kiem_tra_wave.py
```

Chạy báo cáo từ một bản SQLite có bảng `paper_trades`. Dùng đúng phiên bản chiến lược và chính sách của lần ghi. Lệnh mặc định lấy hai phiên bản từ cấu hình hiện tại.

```bash
python -m learning.wave_lab data/learning.db --walk > data/wave-report.json
```

Lệnh mở nguồn bằng SQLite chỉ đọc, sao lưu nhất quán vào thư mục tạm, cập nhật schema trên bản sao và xóa bản sao sau khi chạy. Mỗi sổ chạy trong giao dịch có hoàn tác. Không chuyển hướng đầu ra vào chính tệp nguồn. Báo cáo chi tiết chứa ID nội bộ, nên giữ trong thư mục dữ liệu đã được Git bỏ qua.

Ví dụ kiểm tra riêng ngưỡng R:R, hai cách thoát và hai giới hạn danh mục. Chi phí vận hành 0,20 USDT/ngày ở đây chỉ để minh họa. Mặc định là 0.

```bash
python -m learning.wave_lab data/learning.db --variants rr E1 E3 rolling cooldown --net-rr 1.5 --daily-cost-usdt 0.20 --detail > data/wave-detail.json
python -m learning.wave_lab --help
```

- `--strategy` và `--policy` chọn phiên bản. Kiểm tra hai giá trị này khi `coverage.scoped` bằng 0.
- `--walk` chạy huấn luyện và đánh giá ngoại tuyến. Không ghi mô hình, thay thứ tự tín hiệu hay cấp vốn.
- `--detail` xuất từng ID, thời điểm, lý do, chi phí dự kiến và kết quả khi có. `funded_net_usdt = null` nghĩa là sổ không cấp vốn.
- Với tập giữ lại có dữ liệu, `--holdout` cần `--expect-split` từ `split.sha256` và cùng `--as-of-ms` của lần phát triển. Xem [quy trình khóa mẫu](ALPHA_34.md). Công cụ không giới hạn số lần mở.
- Để ghi phiên bản mã cho lần chạy scanner tiếp theo, đặt biến `SCANNER_COMMIT_SHA` bằng mã Git đủ 40 ký tự lúc triển khai. Trên PowerShell có thể dùng `$env:SCANNER_COMMIT_SHA = git rev-parse HEAD`. Biến này do người triển khai khai báo, công cụ không xác thực máy chủ từ xa.

## Cách đọc kết quả

1. Xem `coverage`, `parity` và `blockers` trước. Mỗi ID cần đúng một quyết định đăng ký SWING khớp phiên bản, thị trường, cặp, hướng và khung thời gian. Nến phải đã đóng tại thời điểm lấy dữ liệu. Mọi nến tới cuối thời hạn phải có đủ, kể cả sau khi E0 thoát. Các dòng thiếu bằng chứng có bộ đếm riêng.
2. Xem `variants.<tên>.baseline` và `strategy`. E0 dùng chính sách đã lưu cho từng ID. Mỗi nhánh giữ đúng tập ID mà cả hai bên đánh giá được. Lệnh hết hạn hoặc bị loại hợp lệ nhận 0R trên mỗi cơ hội. Một nhánh thiếu ATR, sổ giá hoặc dữ liệu bắt buộc khác có thể có ít cặp hơn. Không cộng gộp chênh lệch giữa các tập khác nhau.
3. Xem `paired` để biết số lệnh lời bị bỏ, lỗ tránh được, chênh lệch R trên mỗi setup và ước lượng bootstrap. `breakdown` tách tuần ISO theo quyết định UTC, LONG/SHORT, hạng kết hợp biến động và độ trễ từ đóng nến tín hiệu tới khớp. Mốc 30 phút thuộc nhóm 30–60, mốc 60 và 120 thuộc nhóm 60–120.
4. Đối chiếu `baseline_book` và `book`. Hai sổ bắt đầu với 100 USDT, giới hạn tối đa 1% vốn chịu rủi ro mỗi lệnh, tính lại khối lượng theo stop, độ sâu, ký quỹ và quy tắc hợp đồng. Sổ duy trì các giới hạn tương quan và ngắt rủi ro của dự án. Chốt một phần được làm tròn theo số hợp đồng có thể khớp. Khi cùng mốc thời gian, xử lý chốt và đóng trước khi cấp vốn mới. Thứ tự cấp vốn tiếp theo là giờ quyết định rồi ID.
5. `max_drawdown_r` đo từ các lệnh đã đóng. `max_mark_drawdown_pct` dùng cả lãi lỗ đang mở ở mốc nến và sự kiện. Giá trong nến có thể xấu hơn. `filled_share` là tổng giá trị khớp chia tổng yêu cầu của các vị thế được mở. `after_opex_usdt` trừ phí máy một lần theo thời gian từ quyết định đầu đến hết cửa sổ quan sát cuối, kể cả các khoảng trống. Đây là kịch bản chi phí theo thời gian.
6. `paired.daily` chỉ tổng hợp ngày UTC trọn vẹn có đủ 96 khoảng 15 phút đã ghi nhận scanner hoạt động. Ngày đủ bằng chứng mà không có lệnh vẫn chịu phí. Khoảng trống làm mất khoảng tin cậy theo ngày. Một lần quét hợp lệ trong mỗi khoảng chỉ xác nhận scanner có hoạt động, chưa chứng minh toàn bộ thị trường luôn sẵn sàng.

### Các phương án

| Tên | Quy tắc thử nghiệm |
| --- | --- |
| E0 | Đối chứng theo cấu hình gốc đã lưu. Nhánh chiến lược dùng tỷ lệ lý thuyết. Nhánh sổ tính lại tỷ lệ theo khối lượng cấp vốn. |
| E1 | Bỏ chốt sớm, giữ TP1 và quy tắc dời stop gốc. |
| E1_struct | Đóng toàn bộ tại mục tiêu cấu trúc gần nhất trong TP1, TP2 đạt ít nhất 1,5R theo giá khớp. Bỏ qua nếu cả hai không đạt. Sau 1,5R, thử bảo toàn chi phí dự kiến nếu vẫn còn vị thế. |
| E2 | Chốt 25% ở 1R, hướng tới TP2, kích hoạt trailing sau 1,2R. Khoảng cách mặc định 2 ATR cố định tại tín hiệu. Chỉ siết stop cho nến sau. |
| E3 | Thoát khi đã giữ đủ bốn nến và mức đi thuận lợi nhất dưới 0,2R. |
| E4 | Dời hòa vốn theo chiều và chi phí dự kiến còn thiếu sau phần lãi đã chốt. Có thể trùng E0 nếu phần đã chốt đã đủ bù phí. |
| rr, policy_rr | Kiểm tra R:R ròng tại giá kế hoạch và giá xác nhận. Dùng chung ngưỡng 1,5 cho A và B. Nhánh thứ hai tính cả phần chốt sớm. |
| cost, atr, quality | Thử riêng chi phí tối đa 0,10R và stop tối thiểu 1,2 ATR. Nhánh quality kết hợp rr, cost và atr. |
| expiry4, expiry8, invalidate, next_open | Chờ tối đa 4 hoặc 8 nến tính từ tín hiệu, hủy sau khi nến đóng xuyên stop trước khớp, hoặc khớp thử tại giá mở nến kế tiếp. |
| extension, market | Đo giãn giá theo chiều so với EMA20 và VWAP, mặc định 2 ATR. Lọc khi ROC khung 1h của BTC và ETH cùng ngược chiều và độ rộng thị trường xác nhận trên ít nhất 5 mã. |
| skip_b, skip_high_vol, wide_vol | Chỉ giữ A, bỏ HIGH_VOL hoặc nới stop thêm 0,5 ATR khi HIGH_VOL rồi tính lại khối lượng. |
| rolling, cooldown | Chỉ ảnh hưởng sổ vốn. Tính rủi ro cùng chiều đang mở cộng lỗ ròng đã chốt trong 60 phút cộng ngân sách lệnh mới, mặc định tối đa 3%. Nhánh còn lại nghỉ hai giờ sau ba lần SL lỗ cùng chiều trong một giờ. |
| health | Tạm chặn mở mới ở nhánh thử khi thiếu xác minh đồng hồ, nến, sổ hoặc có khoảng trống chờ sửa. Scanner ghi cảnh báo và vẫn quản lý vị thế hiện có. Không tự đổi chính sách chạy chính. |

Dự báo chi phí dùng phí hai chiều cộng hai lần mức lớn hơn giữa trượt giá cơ sở và nửa spread. Funding dự kiến tính theo chiều, lịch đã biết và thời gian giả định 3 giờ. Không dùng khoản dự kiến được nhận để cho lệnh qua cổng. Khi quyết toán, dùng dữ liệu funding sẵn có hoặc ước tính theo mô hình của tracker. Khi nến chạm cả TP và SL, mô phỏng ưu tiên stop và tính giá mở nếu nhảy qua stop. Mức hòa vốn dự kiến vẫn có thể lỗ.

## Phạm vi kiểm định

- Các nhánh dùng giá và chỉ báo đã ghi khi ra quyết định. Khi xét khớp lần hai, giá xác nhận và giờ khớp thay đổi. Sổ lệnh đóng băng có thể khác thanh khoản thực lúc khớp. Các setup bị loại trước lúc đăng ký không có trong tập dữ liệu. E1_struct có thể lọc bớt cơ hội, nên dùng E1 để tách riêng tác dụng của việc bỏ chốt sớm.
- Báo cáo mặc định tách 15% mốc quyết định cuối nếu có ít nhất hai mốc. Loại khỏi phần phát triển các đường giá đi qua ranh giới. Với một mốc, chỉ có kiểm tra kỹ thuật. Chế độ walk-forward cần ít nhất 20 mốc và tiếp tục kiểm tra ngưỡng dữ liệu từng cửa sổ. Mặc định cần 300 kết quả, 200 lệnh khớp, 30 ngày và đủ hai lớp.
- `training` đếm tác vụ của cả cơ sở dữ liệu, lý do SKIPPED theo từng thành phần và lần chạy mô hình theo chiến lược. `walk` chỉ dùng ID WAVE đã xác minh, có nhãn quan sát được. So Brier và sai số tuyệt đối của kỳ vọng với dự báo hằng trên tập huấn luyện. Mô hình TP trước SL chỉ dùng kết quả chạm một trong hai rào, báo riêng số thoát do thời gian hoặc hòa vốn. Các setup không khớp tham gia dự báo khớp và kỳ vọng chung.
- Bootstrap dùng 2.000 lần lấy lại cả ngày quyết định cho số đo R, tối thiểu 5 ngày có setup. Chỉ trả khoảng khi ít nhất 95% mẫu có giá trị xác định. PnL theo ngày cần tối thiểu 10 ngày trọn vẹn liên tục, dùng khối ba ngày. Đây là mô tả độ bất định trên mẫu. Việc thử nhiều phương án có thể làm kết quả tốt nhất bị thiên lệch.
- Nhật ký `WAVE first_empty` giải thích bước cuối mà một bên còn ứng viên sau chấm điểm. `mirror_before` và `mirror_after` thử cách xử lý phiếu hòa, tỷ số nghịch đảo và tách cờ pha loãng hoặc tăng giá bất thường khỏi điểm định hướng. Phép thử giữ trọng số, tín hiệu ML và khối lượng của cùng mã. Kết quả dừng trước khi dựng kế hoạch, không gọi thêm sổ lệnh.

## Bằng chứng và giới hạn

| Hạng mục | Kiểm thử trong repo |
| --- | --- |
| Sai lệch thời điểm, spread, chốt một phần và funding | `tests/test_wave_parity.py` và 16 ca độc lập trong `kiem_tra_wave.py` |
| Chuỗi sáu lệnh SHORT thua, cửa sổ trượt và thời gian nghỉ | `tests/test_wave_risk.py` dùng tình huống tổng hợp. Thiếu ID gốc để đối chiếu chuỗi trên máy chủ. |
| Điểm vào, đối xứng hai chiều và đường giá sau khớp | `tests/test_wave_entry.py`, `tests/test_paper_side_mirror.py`, `tests/test_wave_replay.py` |
| Huấn luyện tách thời gian và lý do bỏ qua | `tests/test_shadow_walk.py` |
| Đối soát, giới hạn vốn, dữ liệu thiếu, nguồn chỉ đọc và chạy lại | `tests/test_wave_lab.py`, `tests/test_paper_only_guard.py` |

Chưa có bản SQLite và log vận hành của VPS để xác nhận nguyên nhân thiếu LONG, lý do bỏ qua từng tác vụ, mức sinh lời hoặc kết quả sau chi phí vận hành trên dữ liệu thực. Công cụ không tự chọn chiến lược thắng, không gửi lệnh và không cần khóa sàn.

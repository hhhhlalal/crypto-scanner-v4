# Dữ liệu bàn giao đợt C và R9

Mốc đối chiếu `5dc3114`. Phạm vi là các tệp mẫu được lưu trong Git.
**INSUFFICIENT_DATA** cho kết luận trên thị trường. Ba tệp đều là dữ liệu giả lập.
Chưa có bản ghi thị trường kèm bằng chứng nguồn, dấu giờ nhận và độ phủ liên tục
trong bộ mẫu này. Không dùng để chọn vốn, xác nhận độ trễ thực hay chứng nhận lợi nhuận.

## Danh mục và cách phát lại

Bản `synthetic-c-v1` có hai tệp JSONL cho hợp đồng giả `AAA/USDT:USDT` ở sàn `fixture`.
`complete.jsonl` đủ trường cho sáu sự kiện mẫu. `missing.jsonl` là đối chứng thiếu dữ liệu.
Đây là đầu vào kiểm thử cho Agent 1, chưa có trình nạp sáu loại vào scanner.
Mốc T bằng 1900000000000 ms UTC. Bảng ghi độ lệch so với T.
Chỉ đưa sự kiện vào khi `received_ms` không lớn hơn đồng hồ phát lại.
Sắp theo `(received_ms, sequence)` trong mỗi tệp. `event_ms` là lúc sự kiện xảy ra.
Không lấy chỉ số dòng làm bằng chứng chuỗi sổ lệnh liên tục.

| Dữ liệu và nguồn | Thời điểm sự kiện và lúc nhận | Mẫu đủ | Mẫu thiếu hoặc giới hạn |
|---|---|---|---|
| Paper trong [scalp_replay](../scalp_replay.jsonl), bản Git nêu trên | T đến T+4 ms, setup chỉ có giờ nhận | 1 setup, 4 báo giá, update_id 1–4 | Chỉ giá tốt nhất, không suy độ sâu hay độ trễ thực |
| Quy tắc hợp đồng, dòng 1 | Hiệu lực T, nhận +5 ms | Bước giá và lượng 0,01, lượng tối thiểu 0,01, 5 USDT, hệ số 1 | Chỉ có bước lượng, chưa xác minh vốn khả thi |
| Độ sâu, dòng 2–3 | +10/+12 và +14/+16 ms | Ảnh 40 rồi cập nhật 41 nối 40 | Thiếu 41 trước 42. Dừng sử dụng sổ đến khi đồng bộ lại |
| Paper, dòng 4 | +20/+23 ms | LONG 0,2 ở 100,1 | Dòng vẫn có để đối chiếu. Không chứng nhận được giá khớp khi mất chuỗi |
| Funding, dòng 5 | +8 giờ, nhận sau 250 ms | Một kỳ 8 giờ, rate 0,0001, mark 101, tiền −0,00202 USDT | Thiếu mark. Cả hai chỉ có một kỳ, không suy lịch ngoài cửa sổ |
| Hủy niêm yết, dòng 6 | +9 giờ, nhận sau 300 ms | Giá tất toán 98 có nguồn giả lập | Chưa có giá, giữ trạng thái chưa biết |

Thiếu ở cả hai mẫu gồm bậc phí tài khoản, bậc ký quỹ duy trì, nhãn ngành,
quy tắc lịch sử quan sát được và luồng độ sâu liên tục qua nhiều phiên.
Giữ các trường thiếu ở trạng thái chưa xác minh. Không thay bằng 0.
Cần lưu nguồn, phạm vi hợp đồng, mốc hiệu lực, mốc nhận, số thứ tự, khoảng trống,
phiên bản và SHA-256 riêng cho mỗi lô dữ liệu thật trước khi chạy đối chứng.

## Xác minh

[SHA256SUMS](SHA256SUMS) khóa nội dung UTF-8, kết thúc dòng LF. Chạy từ gốc repo
với `sha256sum -c examples/replay_c/SHA256SUMS` trên bản LF hoặc
`python -m pytest -q tests/test_a2_replay_data.py` trên cả Windows.
Kiểm thử đọc lại ba tệp, kiểm tra độ phủ các trường và đưa giá tất toán qua SQLite
tạm. Chưa kiểm tra khả năng dựng lại sổ của Agent 1 trong bộ mẫu này.

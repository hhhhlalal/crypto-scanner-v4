# Dữ liệu bàn giao đợt C và R9

Mốc đối chiếu `5dc3114`. Phạm vi là các tệp mẫu được lưu trong Git.
**INSUFFICIENT_DATA** cho kết luận trên thị trường. Ba tệp đều là dữ liệu giả lập.
Chưa có bản ghi thị trường kèm bằng chứng nguồn, dấu giờ nhận và độ phủ liên tục
trong bộ mẫu này. Không dùng để chọn vốn, xác nhận độ trễ thực hay chứng nhận lợi nhuận.

## Danh mục và cách phát lại

Bản `synthetic-c-v1` có hai tệp JSONL cho hợp đồng giả `AAA/USDT:USDT` ở sàn `fixture`.
`complete.jsonl` đủ trường cho sáu sự kiện mẫu. `missing.jsonl` là đối chứng thiếu dữ liệu.
Bộ kiểm tra ngoại tuyến bên dưới đọc sáu loại sự kiện. Các mẫu chưa được nối vào scanner.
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

## Kiểm tra đầu vào cho R9

Từ thư mục gốc, chạy hai lệnh độc lập trên các mẫu của đợt C.

```bash
python -m learning.capture.replay_inputs examples/replay_c/complete.jsonl
python -m learning.capture.replay_inputs examples/replay_c/missing.jsonl
```

Lệnh đầu trả mã 0. Lệnh sau trả mã 1 kèm bốn lý do gồm `depth_gap`
(ảnh 40, nhận 42 khi chưa có 41), `invalid_rule`, `missing_funding_mark` và
`missing_settlement_price`. Mỗi lỗi có số dòng. Cả hai đều có
`market_evidence=false`. So `sha256` trả về với [SHA256SUMS](SHA256SUMS).
Mã băm giúp nhận diện nội dung, không xác minh được nguồn sàn.

`inspect_file` chỉ kiểm tra cấu trúc sáu sự kiện theo thứ tự của mẫu,
cùng một hợp đồng và một chuỗi độ sâu có ID liên tiếp. Hàm không dựng
sổ, mô phỏng khớp hay phê duyệt mức vốn. Không đưa dữ liệu có `ok=false`
vào báo cáo dù từng dòng có thể đọc được. Hai mẫu dùng thời điểm khớp
làm mốc kiểm tra quy tắc vì không có dấu giờ quyết định riêng.

### Giao diện cho Agent 1

Đối với lịch sử nhiều phiên bản, gọi riêng hàm sau cho từng hợp đồng và
từng thời điểm quyết định thật trong dữ liệu phát lại.

```python
from learning.capture.replay_inputs import rule_at

result = rule_at(history, exchange=venue, symbol=contract, as_of_ms=decision_ms)
if result["rule"] is None:
    blocked[contract] = result["reason"]
else:
    rules_by_symbol[contract] = result["rule"]
```

Giữ toàn bộ rổ khi tính vốn. Nếu `blocked` có phần tử, không kết luận
mức vốn khả thi cho rổ. Không chuyển lại dòng quy tắc thiếu trường vào
`basket_leg_check`. Chỉ dùng lô đã xác minh nguồn và phạm vi độc lập.
Hàm không tự tra cứu sàn và chưa được nối vào luồng vận hành.

- `history` chứa các bản ghi `kind="rule"` theo mẫu. Ghép chính xác
  `exchange` và `symbol`. Chuẩn hóa mã bên ngoài trước khi gọi.
- `event_ms` là thời gian nguồn, `received_ms` là lúc nhận.
  Dùng phiên bản có `effective_at_ms` mới nhất trong các phiên bản
  đã nhận và đã hiệu lực. Nếu có `valid_until_ms`, mốc kết thúc bị loại.
  Kết quả giữ cả ba dấu giờ và `as_of_ms` là mốc truy vấn.
- `quantity_step`, `price_tick`, `min_quantity`, `min_notional` và
  `contract_size` phải là số hữu hạn dương, nguồn phải có tên.
  Các bản cùng mốc hiệu lực phải đồng thuận. Xem `sources` và `fields`
  để xác định nguồn và trường mâu thuẫn hoặc bị thiếu.
- Khi thiếu mốc, hết hạn hoặc mâu thuẫn, hàm không tự dùng lại bản cũ.
  Mẫu kiểm tra rổ 20 mã nằm trong `tests/test_a2_replay_inputs.py`.
  Thiếu một mã chưa nhận thì chưa xác định được mức vốn tối thiểu.
  Khi đã có đủ 20 mã, giá 100 USDT, hệ số 1, tỷ lệ danh nghĩa 1 và
  tối thiểu 5 USDT mỗi mã, tổng tối thiểu là 100 USDT trước các khoản dự phòng.

# 10 · Tỷ lệ khớp và vốn tối thiểu trong mô phỏng PAPER

**Chưa xác định được mức vốn tối thiểu cho nhóm lệnh VPS.** 100 USDT là mức
đã quan sát, đủ để thử vận hành theo giới hạn của tài khoản 100 USDT. Không
thể suy ra một mức vốn cao hơn sẽ khớp đủ mọi lệnh. Đây là phân tích cơ chế
mô phỏng, không phải khuyến nghị nạp tiền hay tăng đòn bẩy.

## Đọc đúng số liệu

Theo bản tổng hợp do chủ hệ thống cung cấp, 22/27 lệnh tới bước xét khối
lượng đã khớp một phần (81,48%), 5/27 dưới giá trị tối thiểu (18,52%). Đây
không phải tỷ lệ khớp theo khối lượng và không phải tỷ lệ vào trên 664 setup.
Cũng không phải chốt một phần ở TP1. 22 vị thế được cấp vốn gồm 19 đã đóng
và 3 còn mở. Bốn trường hợp chặn tương quan và một trường hợp thiếu dữ liệu
nằm ngoài 27 lệnh đó.

Tracker đo R trên mọi cơ hội khớp giả định; tài khoản chỉ ghi PnL tương ứng
với phần được cấp vốn. Bỏ qua lệnh hoặc thu nhỏ khối lượng làm giảm cả lãi lẫn
lỗ tiềm năng, thay đổi ký quỹ và ngân sách cho lệnh sau. Do đó −3,60 R trên
29 lệnh tracker không mâu thuẫn với số dư đã chốt 101,64 USDT. Chưa có các
dòng dữ liệu để kết luận lệnh nào tạo ra chênh lệch, hoặc để tính PnL nếu
khớp đủ. Không quy 1 R của tracker thành 1 USDT. Phải nối theo
`account_id` và `paper_trade_id`, tách vị thế mở, phí, funding, thời điểm,
phiên bản/nhóm dữ liệu; đây là DB nâng cấp tại chỗ từ hai bản mã.

## Phân loại chẩn đoán

- `learning/risk_engine.py:165–218`: giá trị yêu cầu **đã** chịu trần rủi ro,
  chi phí, ký quỹ, đòn bẩy và khoảng an toàn thanh lý. Giảm do ngân sách trước
  bước này khác với khớp một phần sau đó.
- `learning/execution/simulator.py:89–141`: giới hạn độ sâu và trần hợp
  đồng, rồi làm tròn **xuống** theo bước khối lượng và kiểm tra các mức
  tối thiểu. Tỷ lệ dưới 0,999999 nhưng vẫn hợp lệ cùng mang nhãn
  `PARTIAL:depth_or_exchange_cap`. Mức hụt rất nhỏ do bước lượng cũng có thể
  nhận nhãn này. `below_min_notional` xét **sau** mọi giới hạn, không chứng
  minh thiếu vốn.
- Ở bản `982874d`, `learning/research/capital_efficiency.py:84–106` đếm mọi trường
  hợp hụt ngoài trần độ sâu vào nhóm chỉ làm tròn. Bản sửa chỉ tách **báo
  cáo ngoại tuyến** dựa trên dữ liệu được lưu ở bước sizing, trước điều chỉnh
  giá/khối lượng do đi qua nhiều mức sổ lệnh nếu có. Không sửa sổ, logic
  cấp vốn hay cách khớp.

Các bộ đếm trong `liquidity` trên vị thế đã cấp vốn:

- `depth_limited`: trần độ sâu thấp hơn yêu cầu.
- `exchange_limited`: trần giá trị hoặc khối lượng hợp đồng thấp hơn yêu cầu.
- `both_caps_below_request`: cả hai, trừ phần giao khi tính hợp. Không coi
  hai điều kiện đồng thời là hai lệnh; chưa xác định nguyên nhân duy nhất.
- `below_request_by_rounding_only`: không chạm các trần trên và lượng khớp
  đúng bằng phép làm tròn xuống theo bước đã lưu.
- `unattributed_shortfall`: biết tỷ lệ dưới 1 nhưng không đủ bằng chứng để
  quy cho một trong các nhóm trên. Các bộ đếm chẩn đoán dựa trên tỷ lệ
  thực hoặc mức trần, không áp ngưỡng 0,999999 của nhãn `PARTIAL`.

Khi đối chiếu nên đo thêm tổng giá trị khớp / tổng giá trị yêu cầu trên
cùng tập lệnh. Báo riêng tỷ số có và không tính lệnh bị từ chối; số trung
bình của tỷ lệ từng lệnh không thay thế tỷ số tổng.

## Cách tính sàn vốn

Với giá vào P, kích thước hợp đồng C, bước lượng s, quy tắc tại đúng thời
điểm quyết định, gọi:

```text
q_min = s × ceil(max(minQty, minNotional/(P × C)) / s)
N_min = P × C × q_min
k     = (|P − stop| + chi phí bất lợi ước tính mỗi đơn vị)/P
r     = min(rủi ro cấu hình, 0,01) × hệ số ngân sách
m     = trần ký quỹ mỗi lệnh dưới dạng tỷ lệ (mặc định 0,022)
a     = max(1/đòn bẩy tối đa, tỷ lệ ký quỹ tối thiểu để thanh lý sau stop)
E_min = max(N_min × k/r, N_min × a/m)
```

Đây là cận dưới của **vốn tính rủi ro tại thời điểm xét một lệnh độc
lập**, không phải đảm bảo tài khoản có số dư ban đầu tương ứng sẽ khớp.
Phép làm tròn lên chỉ dùng để tính sàn, không áp vào lệnh. Công thức cần
r, m dương; phía đóng/mở, phí, trượt giá, spread và funding lấy đúng từ
adapter và cấu hình. Tỷ lệ ký quỹ phòng thanh lý khi bật là
`d + MMR × (1 + d) + buffer`, với `d = |P − stop| / P`. Xem
`learning/research/capital_levels.py:leg_minimum_notional`,
`learning/portfolio/perpetual_risk.py:min_margin_fraction_for_stop` và
`learning/portfolio/sizing.py:calculate_sizing`.

Khi có vị thế khác, cả ngân sách còn lại theo chiều và toàn tài khoản
phải đủ cho `N_min × k`, ký quỹ tự do ít nhất `N_min × a`; các gate khác
vẫn phải đạt. Nếu trần tham gia độ sâu (mặc định 1% phía khớp), maxNotional
hoặc maxQty quy đổi thấp hơn N_min thì **không mức vốn hữu hạn nào khắc
phục được tại snapshot đó**. Quy tắc chưa biết thì không suy đoán.

**Ví dụ tổng hợp, không phải thông số VPS**: SHORT giá 100, stop 101,
C=1, s=minQty=0,03, minNotional=50, trần 20×, r=1%, m=2,2%, MMR 1%,
đệm 10 bps, phí 4 và trượt 2 bps mỗi phía, dự phòng funding 1 bp/8h trong
8h. q_min=0,51, N_min=51, k=0,011306, a=0,05. Ký quỹ là ràng buộc chính:
51/(0,022 × 20) = 115,909… USDT. Test xác nhận 115,90 bị từ chối,
**115,91 USDT** đạt khi độ sâu 5.100 USDT. Nếu chỉ có 5.099 USDT độ sâu
thì trần 1% là 50,99; ngay cả vốn 1.000 vẫn bị từ chối.

Để đo cho VPS, đóng băng cùng luồng sự kiện, cấu hình, quy tắc hợp đồng,
thời điểm nhận, sổ lệnh, chi phí, phiên bản và chạy `capital_efficiency_report`
ở nhiều mức vốn, mỗi mức dùng sổ tạm mới. Chỉ đổi số dư đầu kỳ. Đăng ký
trước tiêu chí độ phủ (ví dụ không quá 5% bị loại **do thiếu vốn** trong
nhóm đã có dữ liệu và trần thị trường đủ), báo riêng lệnh không khả thi,
lệnh chưa rõ nguyên nhân, tỷ lệ khớp, drawdown, PnL, kiểm tra đối soát và
độ phủ. Chọn mức nhỏ nhất **đã kiểm tra** đạt tiêu chí trên mẫu kế tiếp,
không chọn theo lãi. Vốn lớn còn có thể làm tỷ lệ khớp thấp hơn vì trần
độ sâu không tăng theo vốn. Không dùng replay thiếu dữ liệu làm bằng chứng.

## Kiểm chứng

`python -m pytest -q tests/test_paper_execution_diagnostics.py tests/test_a1_capital_efficiency.py tests/test_paper_only_guard.py`

Các ca tổng hợp tách ma sát làm tròn, hai trần hợp đồng, trần độ sâu, giao
hai trần, thiếu bằng chứng và mức vốn sát biên. Replay hai sổ với yêu cầu
44 USDT, trần 30 USDT cho tỷ lệ khớp 68,18%. Chưa có bản sao DB hoặc tape
gốc để phân loại lại 22 lệnh VPS; chưa đo máy 1 OCPU.

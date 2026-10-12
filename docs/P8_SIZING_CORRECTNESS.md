# P8 / Alpha.32 — Sizing dùng chung và cờ FVG/VWAP

Nền: main `3137232`, P5–P7 đã merge và toàn bộ 5 job CI thành công.

## Đã làm

- `SCALP_FVG_ENABLED` và `SCALP_VWAP_ENABLED` mặc định true, đọc khi khởi động.
  False bỏ qua phép tính tương ứng và nhãn confluence; FVG tắt không được thay
  stop kể cả caller truyền danh sách FVG vào builder. Các phần còn lại của
  scalp vẫn chạy, gồm volume-profile fallback.
- Agent preview và allocation paper gọi cùng `RiskEngine` qua
  `learning/_portfolio_sizing.py`. Loại công thức sizing riêng của agent và
  allocator. Cùng entry, stop, snapshot vốn, cost, contract metadata và giới
  hạn sẽ cho cùng khối lượng/notional/risk/margin.
- Ngân sách tính từ risk equity; trần loss-at-stop gồm phí, slippage, dự phòng
  funding theo horizon, trần tổng risk, trần cùng hướng và budget multiplier
  circuit breaker. Trần risk tại SL vẫn tối đa 1% mỗi lệnh; khi tài khoản cấu
  hình trần thấp hơn (ví dụ 0,25%), preview mặc định cũng tuân theo trần đó.
  Free margin không vượt risk equity trừ reserved margin.
- Reserve fee/slippage trên notional entry và notional tại stop; funding reserve
  dùng cấu hình bps/8h và horizon hiện hành. Không dùng funding credit để tăng size.
  Fill bid/ask đã chứa spread; chỉ model lịch sử cũ cộng spread riêng, không
  cộng spread lần hai cho bid/ask.
- Rule min/max quantity, quantity step, min/max notional, contract size và depth
  cap dùng chung execution simulator. Lượng base và lượng contract được phân
  biệt. Dữ liệu NaN/Inf/bool, side sai, cost âm, hoặc depth không hợp lệ được từ
  chối; không sinh một khối lượng hợp lệ từ những đầu vào đó.
- Chỉ dùng leverage cần thiết, không tự làm tròn leverage vượt cap. Giữ số tiền
  và quantity chưa làm tròn cho ledger; format hiển thị xử lý riêng. Sizing này
  là mô phỏng paper, không gửi mức leverage phân số tới sàn.
- New scalp setup lưu leverage/rule contract từ bundle đã có. Missing vẫn là
  missing; không phát sinh fetch order book hoặc network mới trong matching.
- Position mới ghi `sizing_version=single-entry-risk-v2`, breakdown risk và
  execution audit trong `execution_json`. Không tính lại position/ledger đã mở
  hoặc đã đóng theo sizing mới.
- Fingerprint scalp research và model trial bao gồm mã sizing/execution; scalp
  research còn bao gồm cấu hình SCALP. Trial đang mở không được tự nối bằng chứng
  qua một thay đổi engine hoặc thay đổi cờ indicator.

```dotenv
SCALP_FVG_ENABLED=true
SCALP_VWAP_ENABLED=true
```

Khởi động lại worker sau khi đổi cấu hình. Đây là cờ ablation cơ chế đã có,
không phải ba strategy độc lập mới hoặc lời khẳng định FVG/VWAP sinh lợi nhuận.

## Preview và allocation

`calculate_position_sizing(..., trade=<signal/trade context>, snapshot=<account>)`
đưa horizon, hướng, symbol, phí và metadata vào cùng calculator. Agent scan swing
và scalp tự truyền context hiện có. Gọi API cũ chỉ với entry/stop vẫn được hỗ trợ,
nhưng thiếu context nên không thể suy diễn đầy đủ funding/rule contract.

Preview không giữ chỗ vốn. Khi quote thực chạm entry, allocator vẫn kiểm tra lại
mark/equity, correlation và circuit breaker, dùng giá fill thực. Hai preview
hiển thị cùng lúc không đồng nghĩa hai position đều có thể được cấp vốn. Khi
snapshot hoặc giá thay đổi, khối lượng allocation có thể khác preview; đây là
việc kiểm tra tại thời điểm fill, không phải hai công thức sizing khác nhau.

## Chuyển phiên bản và thí nghiệm

- Không chạy hai phiên bản writer cùng DB. Dữ liệu DB cần backup theo quy trình
  triển khai hiện có trước khi thay worker.
- Một trial/forward đang mở cần hoàn tất trên checkout cũ hoặc dừng bằng công
  cụ quản lý hiện có trước khi đăng ký thí nghiệm mới. Giữ kết quả đã lưu và
  artifact cũ; không sửa fingerprint để vượt gate.
- Tape được ghi bằng code cũ có thể diverge nếu replay bằng sizing mới; dùng
  checkout có app_version khớp tape. Không thay receipt để ép khớp.
- Margin mới dùng leverage hiệu dụng nên có thể khác margin của allocator cũ;
  vốn khả dụng cho position tiếp theo vì vậy có thể khác. Điều này cần được
  đo bằng replay danh mục P9, không được gọi là cải thiện PnL chỉ từ unit test.

## Kiểm thử

Regression P8 chạy preview Agent rồi cho matcher bid/ask cấp vốn thật vào DB:
LONG/SHORT, funding reserve, leverage cap, contract size khác 1, quantity step,
min-notional rejection, same-side risk và circuit breaker. Test cờ kiểm tra phần
calculation tắt không được gọi; FVG không được thay stop. Test identity xác nhận
đổi cờ thay fingerprint. Test safety từ chối đầu vào không hữu hạn/sai hình học.

```bash
python -m pytest tests/test_p8_sizing_correctness.py -q
python -m pytest tests/ -q
node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js tests/test_research_ui.js
```

## Chưa làm

- P9: gate lợi nhuận sau chi phí và replay danh mục đối chứng; block bootstrap/HAC
  cho phụ thuộc thời gian, thay vì coi buffer Brier là confidence interval PnL.
- P10: ma trận phiên bản × metric và phương pháp × regime; ablation từng thay đổi
  trên cohort khóa trước, ghi cả kết quả không đạt.
- P11: routing policy paper theo regime/crowd/covariance sau kiểm chứng.
- Chưa benchmark VPS/DB người dùng, chưa có PnL forward mới, không tăng ngân sách
  risk, không thêm DCA hoặc đặt lệnh sàn.

Kết quả local cuối: 16 regression P8 passed; suite tổng có 837 passed và
74 subtests passed. Một test SIGKILL bị lỗi vì runtime local không đọc được
`/proc/<child-pid>/stat`; không sửa hoặc skip test đó. 14 test JavaScript passed,
compile Python và `git diff --check` passed. CI Linux/Windows trên PR kiểm chứng
lại toàn bộ suite và deployment.

# Nghiệm thu trước khi chạy thử · 14/12/2026

**Được thử ngoại tuyến. Chưa mở phiên paper với dữ liệu thị trường.** Máy kiểm tra không nhận được báo giá WebSocket. Đường phát lại bốn mức vốn vẫn khởi tạo lại tài khoản ở mỗi lô. Cần kiểm tra riêng máy cá nhân sẽ dùng để thử.

## Phạm vi đã kiểm tra

Nền [main cfb8729](https://github.com/hhhhlalal/crypto-scanner-v4/commit/cfb872973341ac0ffb6cc3740041863acb966550) đang ở phiên bản `4.0.0-alpha.32-p8-sizing-correctness`. [#182](https://github.com/hhhhlalal/crypto-scanner-v4/pull/182) đưa [kế hoạch Alpha.33](alpha-33-plan.md) vào repo. Ba bản sửa sau được kiểm tra riêng, sau đó ghép cục bộ trên đúng nền này.

| PR | Phát hiện khi thử | Cách xác minh bản sửa |
|---|---|---|
| [#183](https://github.com/hhhhlalal/crypto-scanner-v4/pull/183) · `2671796` | [Windows](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49117341945/job/151090530826) không xóa được `probe.db` do SQLite còn giữ tệp. | Kiểm tra mọi kết nối đã đóng trước khi dọn thư mục, kể cả khi backup ném lỗi. Hai ca lỗi trước sửa, 8/8 bài liên quan đạt trên Linux sau sửa. |
| [#184](https://github.com/hhhhlalal/crypto-scanner-v4/pull/184) · `717e4ce` | Sổ mất vẫn có thể báo đối soát đạt. Khi mở và đóng cùng mili giây, mã băm có thể xếp hoàn ký quỹ trước lúc giữ ký quỹ, làm báo cáo bỏ mất lần hoàn. | Kiểm tra sổ chỉ đọc, vốn gốc, danh tính và trạng thái lệnh, các bút toán, sổ rỗng. Trước sửa, ca 1 ms đạt nhưng 9 ms mất lần hoàn. Sau sửa cả hai đạt. Nhóm kiểm tra vốn và phát lại đạt 170/170. |
| [#185](https://github.com/hhhhlalal/crypto-scanner-v4/pull/185) · `c6f67c7` | Lệnh trong hướng dẫn lỗi nhập `learning` ở môi trường sạch. Mã thoát lỗi có thể bị bỏ qua. Một lô hỏng vẫn cho mã 0 khi chỉ xem các lô tốt. Ba bộ kiểm toán còn cần `pytest`. | Chạy từ gốc repo, đường dẫn có dấu, tắt `PYTHONPATH`. Thêm `--expected-batches N` để kiểm tra đủ lô, mã băm và mã thoát. Nhóm kiểm thử CLI, thu lô và chất lượng đạt 53/53. |

**Thứ tự đề nghị** là duyệt #183 trước, sau đó kiểm tra lại #184 và #185 trên nền chứa #183. Các PR độc lập đều tách từ `cfb8729`. [CI main](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49178786756) và [CI #183](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49179153047) dùng runner khác với máy cá nhân. Trên main, [Windows Python 3.13](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49178786756/job/151286443982) lỗi một bài vì `probe.db` bị khóa. Trên #183, cả sáu nhóm CI đều đạt. [Windows của #183](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49179153047/job/151287634580) đạt 2.382 bài và 90 ca con, bỏ qua 10 bài. #184 và #185 chưa chứa bản sửa đó, cần kiểm tra lại sau khi gộp.

Trên [Windows #184](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49180274621/job/151291231442) có 2.391 bài đạt và trên [Windows #185](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49180345835/job/151291457031) có 2.392 bài đạt. Mỗi nhánh chỉ lỗi một bài cũ với cùng `WinError 32` tại `probe.db`. Cả năm nhóm CI còn lại của từng nhánh đều đạt. Chưa kiểm tra bản ghép ba PR trên Windows.

## Đối chiếu ngoại tuyến

Dùng Linux x86-64, Python 3.12.16, CCXT 4.5.97, môi trường ảo cài mới từ `requirements.txt` và `pytest`. `pip check` sạch. Dữ liệu mô phỏng và SQLite nằm trong thư mục tách biệt. Không dùng khóa, không khởi động dịch vụ, không gửi lệnh. Ba nhánh ghép được không xung đột. Cây Git sau ghép có mã `84a3c73c33659fb5f8e6118b1ec1aef483f155d9`. Bản chạy toàn bộ pytest có cùng mã Python và kiểm thử, chỉ khác hai tệp hướng dẫn cài đặt.

| Bài kiểm tra | Kết quả |
|---|---|
| Toàn bộ pytest với cấu hình kiểm thử mặc định trên main | 2.390 đạt, 90 ca con đạt, 87 cảnh báo |
| Toàn bộ pytest trên bản ghép có sửa trùng mili giây | 2.417 đạt, 90 ca con đạt, 87 cảnh báo |
| Kiểm toán trên main và bản ghép, trong cấu hình paper | A.1 đạt 13/13, cấp vốn đạt 112/112, sổ tiền đạt 65/65 |
| Giao diện và bộ công cụ | 15 kiểm thử Node đạt, kiểm tra cú pháp hai tệp JS đạt. 26 bài kiểm tra bộ công cụ đạt trên main. |
| Cấu hình dịch vụ | Kiểm tra cục bộ với SQLite mới đạt. Chế độ paper, vốn mặc định 100 USDT, yêu cầu quy tắc và độ sâu, dashboard ở `127.0.0.1`. |
| Dữ liệu giả lập đi qua kiểm tra, phát lại và mở lại sổ | Hai lượt đều đạt. Mỗi lượt có hai lô riêng, mỗi lô bốn mức vốn × hai nhánh. Cả 16 sổ cơ sở mỗi lượt đều qua `integrity_check` và đối soát. Sửa biên nhận hoặc bỏ lô thứ hai đều trả mã 1 khi yêu cầu hai lô. |

Một số bài thuộc nhiều nhóm nên không cộng các con số trong bảng. Khi dùng cờ tắt huấn luyện của phiên paper cho cả bộ pytest, có 20 lỗi kiểm thử và 18 lỗi khởi tạo. Đã tái hiện trong môi trường sạch. Cùng danh sách đó chạy với cấu hình mặc định của các bài huấn luyện giả lập thì đạt. Khi thu dữ liệu paper vẫn phải tắt huấn luyện và thăng hạng. Còn cảnh báo về định dạng mô hình XGBoost và tham số scikit-learn sắp ngừng hỗ trợ.

Lệnh đối chiếu trên checkout riêng, trước khi đặt các cờ tắt huấn luyện cho bước kiểm tra máy.

~~~bash
python -m pip install -r requirements.txt pytest
python -m pip check
python -m compileall -q .
python -m pytest tests/ -q
node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js tests/test_research_ui.js
~~~

Trong môi trường paper tách biệt, dùng ba lệnh `python -m tests.a2_a1_acceptance`, `python -m tests.a2_phase_a_audit` và `python -m tests.a2_money_audit` theo [hướng dẫn cho máy chạy thử ở #185](https://github.com/hhhhlalal/crypto-scanner-v4/blob/c6f67c7ea301fad2e173c9600959c6f56f26d217/docs/reviews/phase-b/reproduce-on-host.md).

### Tải, dừng và mở lại

Lệnh `python benchmarks/r8_paper_pipeline.py --repo . --reuse-connections --events 1000 10000 100000` dùng dữ liệu giả lập với 20 mã. Ở cả ba mức tải, trạng thái trên main và bản ghép trùng nhau. Từng lượt mở lại SQLite và tính lại từ đầu đều khớp. Trên bản ghép, 100.000 sự kiện có p95 là 3,63 ms và p99 là 7,17 ms, RAM đỉnh 147 MB. Đo cùng lúc với các tác vụ khác, không dùng số này để cam kết tốc độ trên Windows.

| Sự kiện | Mã băm trạng thái trên main, 12 ký tự đầu | p95 / p99 mỗi sự kiện trên main | RAM đỉnh trên main |
|---:|---|---:|---:|
| 1.000 | `a060da1cfcea` | 2,59 / 15,18 ms | 91,9 MB |
| 10.000 | `afe1b03cbd1a` | 2,49 / 4,20 ms | 97,8 MB |
| 100.000 | `a08156ae721a` | 4,04 / 8,03 ms | 146,4 MB |

**Giới hạn còn tái hiện được** trong [ca tám sự kiện](alpha-33-plan.md). Ở 100 USDT, chạy liền đóng hai vị thế, số dư 103,699578. Dừng sau sáu sự kiện còn hai vị thế mở, số dư 99,956200. Đưa hai sự kiện cuối vào một lần replay khác thì sổ mới trở về 100,000000 và không còn vị thế nào để đóng. Đọc lại cùng SQLite thành công chưa kiểm chứng được khả năng nối nhiều tệp. Không cộng lãi lỗ của các lô độc lập. Tất cả số dư ở đây thuộc dữ liệu giả lập.

## Điều kiện còn chặn trên máy kiểm tra

Ba lần kiểm tra lúc 06:28, 06:31 và 06:42 giờ Việt Nam ngày 14/12/2026 đều trả mã 1. Hai API HTTPS trả 200. WebSocket lỗi DNS khi kết nối `fstream.binance.com`, BTC và ETH cùng 0 báo giá. Lần cuối ước tính lệch đồng hồ −2.382 ms với thời gian khứ hồi 4.932 ms. Độ trễ cao nên cần đo lại trước khi kết luận đồng hồ máy sai. Sao lưu và khôi phục SQLite đạt 1.000 dòng. Không có scanner đang chạy trên máy kiểm tra.

**Không chạy tiếp lô công khai 60 giây khi kiểm tra môi trường đang lỗi.** Không suy ra tình trạng mạng của máy cá nhân từ máy này.

1. **Agent 1** kiểm tra lại trên Windows với hướng dẫn chạy đã cập nhật sau khi tích hợp. Chỉ cần máy cá nhân có mạng và không ngủ trong thời gian đo. Cần mã 0 ở bước kiểm tra máy và cả ba kiểm toán. Sau đó thử 60 giây, đòi hỏi đủ BTC và ETH, báo giá sau quan sát, `capture_quality` trả 0, `replay_input_only` và không có lý do chặn.
2. **Agent 2** kiểm tra nhận dạng hợp đồng, quy tắc, độ sâu, tuổi báo giá, số cơ hội và từng sổ. Dùng `--expected-batches` khi kiểm tra nhiều lô đã thu theo #185. Chỉ xem là chẩn đoán theo lô. Funding ước tính, thiếu giá đánh dấu hoặc thiếu kỳ quyết toán đều phải hiện rõ.
3. **Trước phiên dài** hoàn thành 33.3 và 33.4. Cần một luồng không mất đoạn, giữ đúng trạng thái khi đổi tệp, khôi phục không ghi trùng, đối chiếu với chạy liền trong 0,000001 USDT từng lệnh và từng sổ. Sau khi xác nhận đủ 60 phút liên tục mới đề xuất thử 6 giờ rồi 24–72 giờ. Không tự động chuyển sang giao dịch thật.

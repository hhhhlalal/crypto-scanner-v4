# Alpha.34 · Kiểm định cơ hội và dòng tiền paper

Mục tiêu của bản này là đo đúng tác động của cổng R:R, cách chốt lời và lựa chọn của WAVE. Giữ nguyên giới hạn vốn, một lần vào lệnh, không DCA và không tự chuyển chiến lược sang giao dịch thật.

## Dữ liệu cần thu

Máy cá nhân có thể chạy scanner trong chế độ PAPER khi người vận hành có mặt. Dùng dữ liệu công khai, đồng bộ giờ máy và ghi lại các khoảng mất kết nối. Trước phiên mới có thể ghi phiên bản mã bằng PowerShell.

```powershell
$env:SCANNER_COMMIT_SHA = git rev-parse HEAD
python main.py --version
```

Khi khởi tạo kho dữ liệu, scanner thêm bảng `paper_rr_opportunities`. Bảng giữ quyết định đầu tiên cho từng `intent_id`, kể cả tín hiệu đã qua bước chấm cuối nhưng bị loại trước khi đăng ký. Các lần quét lại cùng ID không tăng mẫu. Các lần đăng ký sau có thể làm thay đổi trạng thái quan sát của cùng ID. Kết quả lần đầu vẫn được giữ nguyên.

- **WAVE** lưu vùng ban đầu sau khi xử lý thanh khoản và funding, vùng sau cổng, kết quả hai cổng, SL, TP1, phí, trượt giá, nhóm thị trường, giờ quyết định, độ sâu, báo giá và quy tắc sàn khi có. Tín hiệu thiếu ID hoặc chưa có kế hoạch được đếm riêng trong `rr_capture` của lượt quét.
- **SCALP** lưu kế hoạch, thời gian chờ thực thi và thông tin báo giá có sẵn ở quyết định. Giá hỏi mua và chào bán tiếp theo chỉ dùng để khớp. Dữ liệu thiếu tại lúc quyết định vẫn để trống.
- **Giới hạn** gồm dữ liệu trước Alpha.34, ứng viên bị loại trước khi có kế hoạch chấm cuối và khoảng thời gian máy tắt. Không suy ngược vùng cũ từ vùng đã co. Bảng mới không thay thế nhật ký bid/ask hoặc dữ liệu funding.

## Kiểm tra một bản chụp

Dừng tiến trình ghi hoặc tạo bản sao nhất quán bằng SQLite Backup. Giữ bản chụp cố định suốt một đợt. Ví dụ sau dùng PowerShell từ thư mục gốc dự án. Chọn đường dẫn đích chưa tồn tại và giữ dữ liệu trên máy cá nhân.

```powershell
$db = "data/alpha34-snapshot.db"
python -c "import sqlite3,sys,pathlib; p=pathlib.Path(sys.argv[1]); p.touch(exist_ok=False); s=sqlite3.connect(pathlib.Path('data/learning.db').resolve().as_uri()+'?mode=ro',uri=True); t=sqlite3.connect(p); s.backup(t); t.close(); s.close()" $db
python learning_cli.py rr-audit --db $db
python learning_cli.py rr-guard-replay --db $db --output data/rr-study.json
```

`rr-audit` chỉ dùng lệnh đã khớp và có trạng thái thoát hợp lệ. Xem riêng `unresolved_fills`, `centres_outside_zone`, `fills_outside_zone` và `fills_below_min_net_rr`. Chỉ số cuối dùng chi phí quan sát sau khớp, kể cả trượt giá. Sai lệch đã xảy ra không được dùng để đổi quyết định quá khứ.

`rr-guard-replay-v2` tách ba tập kết quả.

| Trường | Ý nghĩa |
| --- | --- |
| `all` | Hai phương án trên những giao dịch nến đã đăng ký. Tập này bỏ sót cơ hội đã bị loại. Phí và trượt giá cơ sở lấy theo cấu hình chạy báo cáo. |
| `quote_execution` | Tổng kết lệnh báo giá đã đóng trong sổ, không khớp lại SCALP bằng nến. |
| `factorial` | Cơ hội trước cổng, tách theo cấu hình. `no_pre_guard_data` hoặc `no_complete_pairs` báo chưa so sánh được. |

Trong `factorial`, đọc `registration`, `reasons`, `wave_trade_status`, `wave_allocation`, `missing` và `skipped` trước khi xem hiệu quả. Cùng ID nối cơ hội với `paper_trades` và `paper_portfolio_positions`. Nhiều tài khoản cùng ID được đánh dấu riêng. `--limit` giới hạn độc lập từng tập theo thời gian tín hiệu.

### Ma trận cố định 2×2

| Phương án | Vùng vào và cổng | Cách thoát |
| --- | --- | --- |
| A | Vùng gốc, dùng R:R ở tâm sau funding | Chốt 50% tại 0,8R |
| B | Như A | Chốt hết ở TP1 |
| C | Vùng sau khi kiểm tra R:R ròng, cùng quyết định với D | Chốt 50% tại 0,8R |
| D | Cổng R:R ròng đã ghi | Chốt hết ở TP1 |

Alpha.34 chỉ nhận cấu hình có cổng ròng bật và chốt toàn bộ. [Alpha.36](ALPHA_36.md) mở rộng sang chính sách chốt một phần và tách từng cấu hình. C là giả thuyết nghiên cứu để tách ảnh hưởng của cách thoát. Mỗi cơ hội qua ít nhất một cổng có mặt ở cả bốn nhánh. Từ chối hoặc hết hạn không khớp nhận 0R. Thiếu nến, mốc giờ sai hoặc lịch sử funding có khoảng trống, mâu thuẫn thì loại cả bộ khỏi so sánh và đếm lý do.

Dùng `gate_full` (D−B) để đo thay đổi cổng khi chốt toàn bộ, `exit_guard` (D−C) để đo thay đổi cách thoát khi giữ cổng và `combined` (D−A) để đo tổng hợp. Đọc thêm `gate_partial` (C−A), `exit_old` (B−A) và `breakdown`. Khoảng 95% gom theo ngày UTC chỉ có giá trị mô tả. Chưa áp thứ hạng toàn thị trường, giới hạn vị thế đồng thời hoặc bước khối lượng vào ma trận này. Dùng sổ WAVE để kiểm tra vốn thật sự được cấp trong mô phỏng.

Cổng chỉ dùng dự toán funding bất lợi và spread lúc quyết định. Kết quả dùng các kỳ trong `(khớp, thoát]` theo dấu LONG/SHORT. Khoản chốt một phần chỉ chịu funding tới lúc đóng nến chốt. `measured` là có lịch sử theo kiểm tra độ phủ, `estimated` là dự toán chia theo thời gian, `unknown` dùng 0 khi thiếu cả hai. Luôn xem số mẫu mỗi loại. Các con số ước tính hoặc chưa biết không đủ để xác nhận lợi thế bằng tiền.

## Kiểm tra báo giá SCALP

Hai lệnh sau dùng cùng chuỗi sự kiện mẫu và hai DB mới, không cần khóa sàn. Giữ nguyên cách thoát khi đo độ trễ. Thay `--exit-rule full_tp1` bằng việc bỏ tham số nếu muốn dùng policy đã cấu hình.

```powershell
python -m learning.scalp_replay --events examples/scalp_replay.jsonl --database data/scalp-fast.db --exit-rule full_tp1
python -m learning.scalp_replay --events examples/scalp_replay.jsonl --database data/scalp-slow.db --exit-rule full_tp1 --order-latency-ms 250
python -m learning.scalp_replay --report-only --database data/scalp-fast.db
```

Chuỗi mẫu chỉ kiểm tra cơ chế. Với dữ liệu thật, giữ nguyên thứ tự nhận, dấu thời gian của sàn và độ trễ quan sát được. Không sinh giá khớp cho thời gian mất kết nối.

## Đối soát và khóa tập kiểm tra WAVE

Chạy hai công cụ trên cùng bản chụp. `0.20` chỉ là chi phí vận hành minh họa theo USDT mỗi ngày. Nhập chi phí phù hợp trước khi chốt thí nghiệm.

```powershell
$at = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
python -m learning.wave_lab $db --as-of-ms $at --daily-cost-usdt 0.20 --detail > data/lab-dev.json
python -m learning.trade_optimizer $db --as-of-ms $at --daily-cost-usdt 0.20 --detail > data/opt-dev.json
```

1. Đọc `coverage.source_ledger`. Đối chiếu từng vị thế đã đóng với dòng tiền tại lúc ghi SETTLE. `component_differences` bắt trường hợp lãi gộp và chi phí sai nhưng bù nhau. `adjusted_differences` báo chênh lệch sau điều chỉnh. `pending_funding` ghi riêng funding cần xác nhận.
2. Đọc `parity.discrepancies` và `parity.cash`. So từng ID giữa sổ nguồn và E0 về thời gian, giá, khối lượng, chi phí, R và tiền. Sai số tiền tối đa 0,000001 USDT. Xem tối đa 20 ID ví dụ mỗi báo cáo. Khác phạm vi cấp vốn có thể làm hai sổ khác nhau. Kiểm tra vốn ban đầu, quy tắc, tài khoản, vị thế cũ và thời gian quan sát trước khi kết luận lỗi. Không sửa trực tiếp sổ cũ.
3. Xem `training.ready`, `guard`, `baseline_book`, `book`, số ngày đủ dữ liệu, sụt giảm tài khoản và chi phí. Bộ chọn cần điểm sau phạt độ bất định dương cho cả kết quả độc lập và chênh lệch trên cùng cơ hội so với E0. Không đủ bằng chứng thì đứng ngoài.
4. Chốt cấu hình, lưu phiên bản mã và báo cáo tập phát triển trước khi mở 15% mốc quyết định cuối. Mỗi công cụ dùng mã `split.sha256` riêng. Mã bao gồm bản sao SQLite nhất quán, thời điểm, điểm chia, cấu hình và danh sách ID. Thay dữ liệu hoặc cấu hình sẽ bị từ chối khi dùng mã cũ.

```powershell
$lab = Get-Content -Raw data/lab-dev.json | ConvertFrom-Json
$opt = Get-Content -Raw data/opt-dev.json | ConvertFrom-Json
python -m learning.wave_lab $db --as-of-ms $lab.as_of_ms --daily-cost-usdt 0.20 --detail --holdout --expect-split $lab.split.sha256 > data/lab-test.json
python -m learning.trade_optimizer $db --as-of-ms $opt.as_of_ms --daily-cost-usdt 0.20 --detail --holdout --expect-split $opt.split.sha256 > data/opt-test.json
```

Không mở tập cuối để chọn tham số. Mã kiểm tra được tính lại khi chạy tập phát triển mới và không ngăn xem nhiều lần. Nếu đã dùng kết quả tập cuối để điều chỉnh, phải thu một kỳ mới.

Trong báo cáo tối ưu, `evidence.status = inconclusive` đi kèm lý do thiếu bằng chứng. `eligible_for_stress_review` chỉ đề nghị kiểm tra tiếp khi các cận dưới 95% về R/cơ hội và USDT/ngày đều dương, cả tuyệt đối lẫn so với E0. Kiểm tra thêm phí tăng, khớp trễ, mất dữ liệu, khởi động lại và sụt giảm theo giới hạn đã chốt. Không có cơ chế tự chuyển sang tiền thật.

## Kiểm thử ngoại tuyến

```powershell
python -m pytest -q tests/test_alpha34_integrity.py tests/test_rr_guard_replay.py tests/test_optimizer_regime.py tests/test_trade_optimizer.py
python scripts/schema_map.py --check
```

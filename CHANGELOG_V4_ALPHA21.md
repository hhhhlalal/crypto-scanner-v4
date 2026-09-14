# Alpha.21 — Phase 1: sửa tồn đọng

Phiên bản hiện tại: `4.0.0-alpha.21.2-family-confluence`.
Mục 1.1 đã merge qua PR #22. Mục **1.2 — confluence theo nhóm** có code,
test và lệnh đối chiếu offline trong PR riêng; còn chờ dữ liệu `bars` thực tế
để hoàn tất điều kiện so sánh trước merge. Mục 1.3 (scanner health-check /
heartbeat) chưa bắt đầu. Đây là changelog chung duy nhất của Phase 1;
các PR sau cập nhật tiếp file này và chờ xác nhận của người vận hành.

## 1. Thay đổi ở mục 1.1

- `VERSION.txt` chỉ chứa chuỗi phiên bản và một ký tự xuống dòng cuối file.
  Bỏ nhãn Alpha.17 đã cũ và chuyển hướng dẫn kiểm tra phiên bản sang README.
- `app_version.py` đọc `APP_VERSION` từ `VERSION.txt` cạnh chính module,
  không phụ thuộc thư mục đang đứng khi gọi CLI. Không còn literal version
  thứ hai phải sửa thủ công mỗi lần bump release.
- File version trống, có nhãn sản phẩm hoặc nội dung nhiều dòng bị từ chối
  rõ ràng; file thiếu không được thay bằng một version dự phòng đã cũ.
  Khi đóng gói/copy source phải giữ `VERSION.txt` cạnh `app_version.py`.
- `learning_cli.py --version` in chuỗi thuần, không còn tiền tố
  `Crypto Scanner `, để output khớp `VERSION.txt`. Đây là thay đổi format
  của riêng cờ này; các lệnh CLI khác giữ nguyên giao diện.
- Mọi nơi đang import `APP_VERSION` tiếp tục dùng cùng tên và nhận version
  mới khi khởi động lại ứng dụng. Các tiến trình đang chạy giữ version đã import.

## 2. Không thay đổi ở mục 1.1

PAPER/READ-ONLY. Không gửi lệnh thật. Không đổi công thức signal/score,
`confluence_ratio`, ngưỡng `CONSENSUS`, entry policy, exit policy hoặc phân bổ vốn.
Không đổi strategy/policy/target version của dữ liệu nghiên cứu hay model.
Không thay đổi point-in-time query, purge gap, điều kiện mở holdout một lần,
schema SQLite hoặc kết quả nghiên cứu đã lưu.

Phase 2 và Phase 3 chưa được triển khai. Phase 3 chỉ bắt đầu sau khi Phase 1
và Phase 2 đã merge và toàn bộ kiểm thử xanh.

## 3. Kiểm định mục 1.1

- Test đối chiếu output CLI với `VERSION.txt` và `APP_VERSION`, gọi CLI từ
  thư mục khác và xác nhận lệnh version không tạo DB.
- Test đổi riêng `VERSION.txt` làm module trả version mới, không sửa Python.
- Test từ chối file version trống hoặc còn chứa nhãn/hướng dẫn kiểu cũ.
- Thêm `pytest.ini` để `pytest tests/` tìm được các module root khi gọi bằng
  console script. CI cài pytest ở bước kiểm thử và chạy toàn bộ test qua pytest,
  bao gồm các test `unittest` hiện có; không thêm dependency vào scanner runtime.
- Kiểm thử cục bộ: `pytest tests/` có **393 test pass**, không skip;
  7 test JavaScript pass. `py_compile` sạch trên cả 99 file Python và
  `git diff --check` sạch.

```powershell
python learning_cli.py --version
Get-Content VERSION.txt
```

Trên Linux/macOS dùng `cat VERSION.txt`. Ở mốc 1.1 hai kết quả cùng là
`4.0.0-alpha.21.1-version-sync`; ở bản hiện tại cùng là
`4.0.0-alpha.21.2-family-confluence`.

## 4. Mục 1.2 — confluence theo nguồn thông tin

### Phép đo mới

`_aggregate_family_votes()` gom các vote thô theo đúng bốn nhóm:

| Family | Vote |
|---|---|
| `trend_structure` | `ema_ribbon`, `price_vs_ema200`, `supertrend`, `ichimoku_cloud` |
| `momentum_oscillator` | `macd_momentum`, `macd_cross`, `rsi`, `stoch_rsi`, `roc_momentum` |
| `trend_strength_filter` | `adx_di` |
| `breakout` | `donchian_breakout` |

Mỗi nhóm có một vote theo đa số có hướng; hoà hoặc toàn trung lập là 0.
Vote chưa ánh xạ có nhóm riêng `method:<name>`, kể cả khi tên vote trùng
với tên family chuẩn. Input vote không bị sửa. `_compute_confluence()`
tính tỷ lệ phía đa số trên các family có hướng; nhóm 0 không vào mẫu số,
không còn nhóm có hướng thì trả 0.5 như quy ước cũ.

Ví dụ 9/11 vote thô cùng chiều nhưng hai family lớn cùng chiều, ADX và
breakout ngược chiều: confluence đổi từ 9/11 thành 2/4 = 0.5. Đồng thuận
trên cả bốn family vẫn là 1.0. Tỷ lệ 1.0 không khẳng định đủ bốn nhóm xác
nhận: có thể chỉ một nhóm còn vote có hướng. Nhóm theo công thức không
phải bằng chứng độc lập thống kê; tỷ lệ mới không nhất thiết luôn thấp hơn.

### Phạm vi thay đổi và tương thích

- Giữ nguyên `_score_from_votes()`, logic tạo 11 vote, chỉ báo, điểm volume,
  trọng số timeframe và công thức Total_Score. Không đổi hướng nền LONG/SHORT.
- Giữ feature ML `confluence_ratio` theo định nghĩa vote thô đã dùng trong
  dữ liệu/model cũ. `TAResult.legacy_confluence_ratio` lưu phép đo đó; vector
  feature, P(up) và phần đóng góp ML vào Total_Score không âm thầm đổi.
  `TAResult` do caller cũ tự dựng vẫn được hỗ trợ khi field mới là `None`.
- Gate TIDE của scalp tiếp tục dùng tỷ lệ vote thô để giữ timing entry hiện có.
- Confluence hiển thị trong `TAResult`/`ScoreResult`, gate swing STRONG/QUALIFIED,
  gate confluence hiện có trong scanner và phần đóng góp 10% confluence trong
  `setup_score` dùng phép đo family. **`setup_score`, `setup_grade`, số setup
  qua gate và mức STRONG/QUALIFIED/WEAK có thể đổi**; không tuyên bố mọi điểm
  0–100 hoặc mọi danh sách setup đều bất biến.
- Không sửa công thức entry/SL/TP, exit policy, phân bổ vốn, model artifact,
  schema/feature order, strategy/policy/target version hoặc dữ liệu cũ.
  PAPER/READ-ONLY, không gửi thông báo hay lệnh thật khi chạy đối chiếu.
- Không thay đổi point-in-time query hiện có, purge gap, điều kiện mở holdout
  một lần hoặc các kết quả nghiên cứu đã niêm phong.

### Review ngưỡng CONSENSUS

Giữ `MIN_CONFLUENCE_RATIO=0.65` và `QUALIFIED_MIN_CONFLUENCE_RATIO=0.58`.
Ở một timeframe, 0.65 vẫn chấp nhận 2/3 và 3/4 family có hướng, loại 1/2.
Sau trộn nhiều timeframe vẫn có các giá trị trung gian, nên không suy ra
phân bố grade mới chỉ từ bốn mức 0.5, 2/3, 0.75, 1.0. Không tự hạ ngưỡng
để bù số setup khi chưa có phân bố thực tế; lệnh audit không tối ưu ngưỡng.

### Đối chiếu offline trước merge

```powershell
python learning_cli.py confluence-audit --db data/learning.db --max-samples 240 --stride 4 --output confluence-audit.json
```

Có thể giới hạn bằng `--exchange`, `--symbols` và cố định cutoff bằng
`--as-of-ms`. Ngân sách tối đa 2.000 snapshot cho toàn bộ báo cáo, chia đều
giữa các series đủ dữ liệu rồi trải theo thời gian trước khi tính TA/grade.
Không chọn mẫu theo score, outcome hoặc lợi nhuận. Các exchange được tách riêng.

- Kết nối SQLite `mode=ro`, `query_only`, một read snapshot; không tạo
  `LearningStore`, không migrate DB, không đọc bảng label/outcome/holdout.
- Mỗi timeframe cần warmup `max(ema_slow + 5, 210)` như historical bootstrap.
  Cắt nến tới signal-time trước khi tính TA; kiểm tra thiếu nến, stale và
  continuity. Thêm nến tương lai không thay đổi kết quả của cutoff đã cố định.
- Dùng lại `analyze_symbol`, scorer rule-only và `finalize_setup_score`.
  Hai nhánh dùng cùng cửa sổ nến và inputs, chỉ thay phép đo confluence.
  Báo cáo A/B/none, chuyển grade/verdict, phân bố confluence, coverage,
  family votes từng timeframe và cấu hình dùng để tái lập.
- ML tắt, sentiment 50, derivatives trung lập, không có order book/taker
  lịch sử. Đây là **historical proxy về grade**, không phải PnL thực thi hay
  replay đầy đủ setup live. Bảng `bars` không có lịch sử revision/vintage;
  báo cáo không nhận là snapshot quan sát thực tại thời điểm quá khứ.
- Kiểm tra điểm nền và feature legacy cũ/mới khớp; không ghi lại sample,
  train model, chọn candidate, mở holdout hoặc tự cho phép promotion/merge.
- DB rỗng/không đủ cửa sổ trả `insufficient_data`, 0 mẫu và tỷ lệ grade null;
  có mẫu thì `descriptive_only` / `manual_review_required`. `--output` không
  được trùng DB đầu vào hoặc WAL/SHM.

**Tình trạng dữ liệu:** hai DB có trong workspace đều có 0 hàng `bars`;
archive source cũ đã kiểm tra cũng không có DB. Lệnh audit trên DB hiện có
trả `insufficient_data`, 0 mẫu. Các fixture test là dữ liệu tổng hợp để
kiểm tra code, không dùng thay cho backtest trên dữ liệu người vận hành.
PR mục 1.2 giữ dạng **draft, chưa merge** cho đến khi nhận DB/báo cáo thực tế,
so phân bố grade cũ–mới và hoàn tất review ngưỡng. Mục 1.2 chưa được coi là
hoàn tất toàn bộ điều kiện nghiệm thu chỉ vì test code xanh.

### Kiểm thử mục 1.2

- Test gộp family, hoà/trung lập, vote lạ và trường hợp tên trùng family.
- Test trọng số đa timeframe, điểm trend, feature/P(up)/Total_Score và
  gate TIDE giữ tương thích.
- Replay thật qua TA trên fixture: giới hạn tổng mẫu, tách exchange,
  bất biến khi thêm nến tương lai, từ chối gap/thiếu warmup, DB chỉ đọc,
  CLI không tạo/migrate DB và không ghi đè DB bằng file báo cáo.
- Kiểm thử cục bộ: `python -m pytest tests/ -q` có **405 test pass**, không
  skip; 7 test JavaScript pass. `py_compile` sạch trên 102 file Python,
  `git diff --check` sạch. CLI, `APP_VERSION` và `VERSION.txt` cùng trả
  `4.0.0-alpha.21.2-family-confluence`.

### Sửa CI Windows trong cùng mục 1.2

- CI Windows Python 3.13 phát hiện 5 test lỗi khi dọn thư mục tạm vì fixture
  giữ file SQLite mở (`WinError 32`). Context của connection chỉ kết thúc
  transaction, không tự đóng connection. Các assertion tính toán không lỗi.
- Fixture và các truy vấn chuẩn bị/kiểm tra dữ liệu test nay dùng
  `contextlib.closing` bên ngoài transaction để commit/rollback rồi đóng file
  tường minh, không phụ thuộc garbage collector hoặc hành vi xoá file của OS.
- Thêm regression test giữ tham chiếu mạnh tới connection, xác nhận writer
  fixture và reader audit đã đóng khi trả về; test tái hiện được lỗi cũ trên
  Linux. Không skip test Windows hoặc bỏ qua lỗi cleanup.
- Bản sửa chỉ đổi test và changelog. Giữ phiên bản mục 1.2; `VERSION.txt`,
  `APP_VERSION` và CLI vẫn đồng bộ. Không sửa runtime confluence/scorer,
  thresholds, entry/exit/capital, DB người vận hành hoặc cơ chế chống leakage.
- Sau sửa, `python -m pytest tests/ -q`: **406 test pass**, không skip;
  `py_compile` trên 102 file Python, đối chiếu version và `git diff --check`
  đều sạch. CI Windows phải chạy xanh trước khi đóng việc sửa lỗi này.

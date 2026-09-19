# Alpha.21 — Phase 1: sửa tồn đọng

Phiên bản hiện tại: `4.0.0-alpha.21.6-scanner-health-hardening`.
Mục 1.3 tiếp nối bản push 1e32524 được mô tả tại mục 6; các phần dưới giữ lịch sử nghiệm thu.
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


## 5. Mục 1.3 — scanner health-check / heartbeat

### Vấn đề

Trước bản này, nếu vòng lặp chính (`main.py:run_forever`) lỗi liên tục nhiều
chu kỳ, bị exchange rate-limit/chặn IP kéo dài, hoặc gửi thông báo ntfy thất
bại liên tiếp, hệ thống chỉ ghi log — không có cảnh báo chủ động. Vận hành
24/7 không người canh có thể gặp tình huống scanner "chết âm thầm" (hoặc chỉ
gửi thông báo thất bại âm thầm) mà không ai biết cho tới khi tự phát hiện.

### Thay đổi

- Thêm `scanner_health.py` (module mới, root level — cùng nhóm với
  `notifier.py`/`scanner_core.py`, không phải `learning/*`): `HealthDecision`
  (dataclass quyết định) và `ScannerHealthMonitor` (state machine đếm lỗi/
  heartbeat). Toàn bộ logic THUẦN, không I/O, nhận đồng hồ (`_now`) tiêm vào
  được để test không phụ thuộc thời gian thật.
- `ScannerHealthMonitor.observe_cycle(cycle_ok, notify_ok)` gọi đúng 1 lần
  sau mỗi chu kỳ quét, trả về quyết định gồm 4 cờ độc lập:
  `send_failure_alert` (lỗi chu kỳ quét liên tiếp ≥ ngưỡng),
  `send_notify_failure_alert` (gửi ntfy thất bại liên tiếp ≥ ngưỡng — **elif**
  với alert phía trên, không gửi 2 cảnh báo lỗi cùng lúc 1 chu kỳ),
  `send_recovery_notice` (chỉ bắn đúng 1 lần khi vừa hồi phục sau 1 chuỗi lỗi
  thật, không lặp lại ở các chu kỳ ok kế tiếp), `send_heartbeat` (định kỳ,
  bị nén lại nếu cùng chu kỳ đã có 1 trong 2 loại alert lỗi ở trên).
- Heartbeat KHÔNG bắn ở chu kỳ đầu tiên: mốc heartbeat được đặt tại thời điểm
  khởi tạo monitor, không phải `None` — vì chu kỳ đầu đã có báo cáo đầy đủ
  riêng ("1 • Tin tức thị trường"), heartbeat chỉ có ý nghĩa sau khi đã chạy
  một khoảng thời gian.
- Thêm `ScannerHealthConfig` vào `config.py` (mục 10, theo đúng pattern
  dataclass + `validate()` + singleton + gọi validate ngay khi import — như
  mọi config khác): `SCANNER_HEALTH_ENABLED` (mặc định `true`),
  `SCANNER_HEALTH_MAX_CONSECUTIVE_FAILURES` (mặc định `3`),
  `SCANNER_HEALTH_FAILURE_ALERT_COOLDOWN_SECONDS` (mặc định `1800`),
  `SCANNER_HEALTH_HEARTBEAT_INTERVAL_SECONDS` (mặc định `3600`).
- Thêm `NtfyNotifier.send_system_alert(title, message, ...)` trong
  `notifier.py` — tái dùng đúng `_send_lock`/`_send_text` (cùng cơ chế HTTP/
  retry với các `send_*` khác), không tạo kết nối/luồng gửi riêng. Priority
  mặc định `"4"` (dưới mức `"5"` của breaking news, để không lấn át tin thật
  sự khẩn cấp).
- Nối vào `main.py:run_forever`: khởi tạo `health_monitor` từ
  `SCANNER_HEALTH` (bỏ qua hoàn toàn — no-op — nếu tắt qua `.env`). Tách 3
  lệnh gửi thông báo hiện có (`send_report`/`send_setup_updates`,
  `send_paper_updates`) vào một `try/except` RIÊNG để `notify_ok` phản ánh
  đúng bước gửi, không lẫn với lỗi bước quét. Gọi `observe_cycle(...)` sau
  mỗi chu kỳ (dù thành công hay lỗi) rồi thực thi quyết định qua
  `_apply_health_decision()` — hàm này CHỈ làm I/O (log + gọi
  `send_system_alert` nếu ntfy đang bật), không có logic quyết định riêng.
  Luôn `log.critical`/`log.info` bất kể ntfy bật hay tắt, để tắt ntfy (mặc
  định) không đồng nghĩa mất hoàn toàn tín hiệu vận hành.

### Sửa kèm (phát hiện khi làm mục 1.3, cùng nhóm lỗi với mục 1.1)

- `main.py --version` có 2 chỗ (early-exit trước khi import aiohttp/ccxt, và
  action `version` của argparse) vẫn còn tiền tố `"Crypto Scanner "` thừa —
  sót lại từ trước mục 1.1 (mục 1.1 khi đó chỉ sửa `learning_cli.py`). Đã bỏ
  tiền tố ở cả 2 chỗ để khớp `VERSION.txt`, cùng lý do và cùng cách làm mục
  1.1 đã áp dụng cho `learning_cli.py`. Nhánh argparse thực tế không thể
  chạm tới khi gọi `python main.py --version` (early-exit ở đầu file luôn
  chặn trước) — sửa để nhất quán/phòng hờ nếu sau này có người tái cấu trúc
  bỏ early-exit, không phải vì nhánh đó đang chạy sai trong thực tế.
- Tách notify khỏi cycle trong vòng lặp chính (xem trên) cũng vô tình sửa
  một điểm log gây hiểu nhầm có sẵn: trước đây nếu `send_report` ném lỗi,
  log sẽ ghi "Chu kỳ quét gặp lỗi không lường trước" dù bản thân việc QUÉT
  đã thành công — chỉ bước GỬI thất bại. Nay log đúng nguồn gốc lỗi.

### Không thay đổi ở mục 1.3

PAPER/READ-ONLY. Không đổi công thức signal/score, `confluence_ratio`,
entry/exit policy, phân bổ vốn. Không đổi hành vi của bất kỳ `send_*` nào đã
có trên `NtfyNotifier` (chỉ thêm method mới). Không đổi nội dung hay tần suất
báo cáo định kỳ (`send_report`/`send_setup_updates`/`send_paper_updates`) —
chỉ bọc thêm try/except quan sát xung quanh, không đổi cách chúng được gọi.
Không đổi bất kỳ config nào khác ngoài việc thêm mới `ScannerHealthConfig`.

### Kiểm định mục 1.3

- `tests/test_scanner_health.py` (mới, 13 test, KHÔNG cần network/DB/aiohttp/
  ccxt/lightgbm — chạy được bằng `python -m unittest` với môi trường chỉ có
  Python chuẩn + stdlib): ngưỡng cảnh báo đúng biên, cooldown chặn spam đúng
  hạn rồi cho phép lại sau khi hết hạn, reset bộ đếm khi thành công, hồi phục
  chỉ báo đúng 1 lần sau chuỗi lỗi thật (không báo hồi phục nếu chưa từng lỗi
  tới ngưỡng), đếm lỗi gửi thông báo độc lập với lỗi chu kỳ quét,
  `notify_ok=None` không ảnh hưởng bộ đếm, cả 2 loại lỗi cùng lúc chỉ gửi 1
  cảnh báo gộp (không phải 2), heartbeat không bắn ở chu kỳ đầu và bị nén khi
  trùng chu kỳ có alert lỗi, config sai bị từ chối ngay khi khởi tạo,
  `from_config()` đọc đúng giá trị từ `config.SCANNER_HEALTH`.
- Thêm `test_main_py_version_flag_matches_version_file` vào
  `tests/test_app_version.py`, cùng dạng với test đã có cho
  `learning_cli.py` — chạy `main.py --version` qua subprocess thật, so với
  `VERSION.txt`.
- Kiểm thử cục bộ trong môi trường KHÔNG có `aiohttp`/`ccxt`/`lightgbm`/
  `pandas-ta-classic` cài sẵn (chỉ có Python 3.12 + pandas/numpy/scipy/
  scikit-learn có sẵn từ trước — không tự ý cài thêm gói nào):
  `python -m unittest discover -s tests -p "test_*.py"` chạy được **379/379
  test được thu thập, trong đó 361 pass thật, 12 skip có điều kiện rõ ràng
  (lightgbm/aiohttp), và đúng 6 lỗi import/setUpClass — cả 6 đều bắt nguồn từ
  `market_data.py`/`live_prices.py` cần `aiohttp` hoặc `learning/trainer.py`
  cần `lightgbm`, không file nào trong số đó bị đụng tới ở mục 1.3.** Không
  chạy được `pytest` đầy đủ như CI (thiếu `aiohttp`/`ccxt`/`lightgbm`/
  `pandas-ta-classic` trong môi trường kiểm thử này) — **CI Windows/Linux đầy
  đủ dependency vẫn cần chạy xanh trước khi merge**, đây chỉ là xác nhận cục
  bộ tối đa có thể trong điều kiện môi trường hạn chế, không thay thế CI.
  `python -m py_compile` sạch trên toàn bộ file `.py` trong repo.
  `python main.py --version`, `python learning_cli.py --version` và
  `VERSION.txt` cùng trả `4.0.0-alpha.21.3-scanner-heartbeat`.

### Còn để ngỏ, không thuộc phạm vi mục 1.3

- Không thêm cấu hình gửi cảnh báo qua kênh nào khác ngoài ntfy/log — nếu
  ntfy tắt (mặc định) và không ai đọc log, vẫn không có cách "đánh thức"
  người vận hành. Đây là giới hạn đã biết, không phải lỗi.
- Ngưỡng mặc định (3 lỗi liên tiếp, cooldown 30 phút, heartbeat 1 giờ) là ước
  lượng hợp lý ban đầu, CHƯA được kiểm chứng bằng dữ liệu vận hành thật —
  người vận hành nên tự điều chỉnh qua `.env` sau một thời gian quan sát.


## Sửa hợp đồng VERSION.txt sau commit 1e32524

Khôi phục newline cuối chuỗi Alpha.21.5 để output `learning_cli.py --version`
và `main.py --version` khớp chính xác file. Giữ APP_VERSION đọc cùng nguồn;
không sửa assertion, thuật toán, chính sách hoặc dữ liệu vận hành.

## 6. Alpha.21.6 — hoàn thiện mục 1.3 sau review commit 1e32524

Tiếp nối implementation người vận hành đã push; không áp lại bản cũ hoặc
hạ version về Alpha.21.3. Review chi tiết và các việc để PR riêng tại
[review upstream](docs/reviews/2026-09-19-upstream-review.md).

### Đổi gì

- Sửa newline cuối `VERSION.txt`; hai CLI và `APP_VERSION` tiếp tục cùng một
  nguồn version. Giữ test so sánh chính xác, không bỏ qua lỗi baseline.
- Heartbeat/health chạy task riêng trong `main.py`, độc lập với setup mới và
  việc scan đang await I/O. Scan hoàn tất nhưng 0 symbol được đánh giá tính
  là lỗi vận hành; 0 setup với symbol hợp lệ không phải lỗi.
- Thu thập 418/429 và CCXT RateLimitExceeded/DDoSProtection ngay trước các
  fallback có sẵn; không thêm request, không thay cache/limiter/cutoff.
  Lỗi lặp đủ 300s, không có khoảng yên lặng quá 180s, mới cảnh báo kéo dài.
- Theo dõi report/setup/paper/intrabar/news theo từng batch gửi thật. Batch
  thất bại một phần không được coi thành công; no-op và heartbeat không xóa
  lỗi report. Cảnh báo khi pending/failed quá 600s. Startup full report lỗi
  sẽ được thử lại với snapshot chu kỳ tiếp theo cho đến khi gửi thành công.
- Mặc định: 3 chu kỳ lỗi; heartbeat 3600s; cooldown 1800s; scan stale 900s;
  poll 10s; health delivery timeout 30s kể cả chờ lock. Cấu hình trong
  `ScannerHealthConfig.validate()` và `.env.example`; giữ tên env cũ.
- Gộp điều kiện đến hạn vào một thông báo, báo DEGRADED khi còn sự cố.
  Timeout/lỗi gửi health không làm dừng scanner; thử lại sau cooldown,
  dọn task khi shutdown. `NTFY_ENABLED=false` vẫn không gửi HTTP; ghi log.

### Không đổi gì / giới hạn

PAPER/READ-ONLY; không đặt lệnh thật. Không đổi công thức signal/score,
confluence, entry/exit, phân bổ vốn, kết quả paper, schema DB, model,
point-in-time query, purge gap hay điều kiện mở holdout một lần.
Không nối bản lab root, đổi status CLI hoặc triển khai Phase 3 trong mục này.
Health chỉ giám sát trong process: không phát hiện được process đã chết hoặc
whole event loop bị chặn; kênh ntfy hỏng hoàn toàn thì chỉ log cho tới khi gửi
lại được. Restart làm reset bộ đếm RAM. Không gửi thông báo thật trong test.

### Kiểm định

Test đồng hồ giả, HTTP loopback và stub transport: gửi False/partial, no-op,
pending timeout, 429 trước cache fallback, heartbeat độc lập, DEGRADED trong
cooldown, giới hạn cấu hình và shutdown. Giữ nguyên test cũ.
Kết quả full regression và CI được ghi trong PR theo đúng commit đã kiểm thử.

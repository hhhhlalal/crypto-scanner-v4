# Alpha.21 — Phase 2: bổ sung cho nhất quán convention

Phiên bản hiện tại: `4.0.0-alpha.21.8-status-overview`.
Phase 1 đã merge qua PR #22/#23/#24. Phần Alpha.21.7 cuối file là bản nghiệm thu
mục 2.1 sau review; các mục cũ bên dưới được giữ làm lịch sử bản push, không phải
xác nhận rằng đường import của bản cũ đã dùng config. Mục 2.2 `overview` được bổ sung ở Alpha.21.8 bên dưới.
Phase 3 vẫn chờ toàn bộ Phase 2 merge và test xanh.

## 1. Mục 2.1 — đưa macro_correlation.py và session_breakout_lab.py về đúng
convention cấu hình

### Vấn đề

Mọi lab khác (`entry_policy_lab.py`, `exit_policy_lab.py`, `execution_lab.py`,
`regime_evaluation.py`...) đều có dataclass config riêng trong `config.py`
kèm `.validate()`, đọc từ `.env`. Nhưng `macro_correlation.py` và
`learning/session_breakout_lab.py` (thêm ở Alpha.20) lại hardcode hằng số
ngay trong module — muốn đổi ngưỡng phải sửa source code.

Trong lúc rà lại `session_breakout_lab.py` để làm mục này, phát hiện thêm
một rủi ro tiềm ẩn KHÔNG liên quan trực tiếp đến việc thiếu config: các
ngưỡng gate (`research_terminal:120`, `research_filled:40`,
`holdout_terminal:60`, `holdout_filled:20`...) được khai báo **hai lần độc
lập** — một lần trong dict `report['gates']` (chỉ để hiển thị) và một lần
riêng trong chính điều kiện `if`/`eligible=[...]` thực thi gate. Hai nơi này
trước đây không có cơ chế nào đảm bảo luôn khớp nhau; sửa một chỗ mà quên
chỗ kia sẽ khiến báo cáo hiển thị ngưỡng SAI với ngưỡng thực sự được áp dụng.
Việc đưa cả hai vào cùng đọc từ `self.config` khắc phục luôn rủi ro này như
một tác dụng phụ của việc thêm config, không phải mục tiêu ban đầu.

### Thay đổi

**`config.py`**: thêm `MacroCorrelationConfig` (9 trường: `coins`,
`short_window_days`, `long_window_days`, `short_window_min_pairs`,
`long_window_min_pairs`, `lookback_days`, `stale_after_days`,
`min_periods_for_stability`, `provider_timeout_seconds`) và
`SessionBreakoutLabConfig` (14 trường — xem `.env.example` mới cho danh sách
đầy đủ), cả hai theo đúng pattern dataclass + `validate()` + singleton +
validate ngay khi import.

Giá trị mặc định của MỌI trường được xác nhận khớp CHÍNH XÁC hằng số hardcode
cũ (xem phần Kiểm định) — đây là REFACTOR thuần tuý, không đổi ngưỡng nào.

**CỐ Ý KHÔNG đưa vào config** (giữ nguyên hardcode, có comment giải thích tại
định nghĩa từng class trong `config.py`):
- `SOURCES` (định nghĩa provider Stooq/Yahoo trong `macro_correlation.py`) —
  dữ liệu cấu trúc lồng nhau (URL, ticker), không phải ngưỡng số.
- Tỷ lệ Fibonacci `.382/.5/.618` trong `fibonacci_filter()` — đây là ĐỊNH
  NGHĨA của chính phương pháp đang kiểm chứng, đổi số nghĩa là đổi phương
  pháp, không phải "tune" nó.
- Random seed cố định của bootstrap (`np.random.default_rng(20260912)`) —
  CỐ Ý không cho đổi qua `.env`, để không ai "quay lại" tới khi ra kết quả
  "significant" (p-hacking qua seed).
- Mức alpha `.025` trong `paired_evidence()` — đã gắn với cách giải thích
  hiệu chỉnh Bonferroni in thẳng trong report (`'one-sided alpha .025 per
  candidate; two fixed hypotheses'`); đổi số mà không đổi chú thích sẽ làm
  sai lệch giải thích đó.
- Danh sách khung thời gian ORB thử (`15m/5m/1m`) và tập `bar_interval_ms`
  cho phép trong `orb_filter()` — gắn chặt hai chỗ với nhau trong code, tách
  ra config rủi ro cao hơn lợi ích cho một lần đơn giản hoá.
- Công thức lấy mẫu "≤8 snapshot/ngày" nhúng trong chuỗi SQL của
  `_load_plans()` — đổi đòi hỏi viết lại công thức ceiling-division ngay
  trong SQL text, rủi ro cao hơn lợi ích.

**`macro_correlation.py`**: `MacroCorrelation.__init__` nhận thêm tham số
`config` (mặc định `MACRO_CORRELATION` singleton — mọi call-site hiện có
không truyền config tiếp tục chạy y hệt trước). `rolling()` đổi từ
`@staticmethod` thành instance method để đọc `self.config` cho ngưỡng
mẫu tối thiểu (giữ đúng ngữ nghĩa fallback cũ: bất kỳ `window` nào khác
`short_window_days` đều dùng ngưỡng "dài", không chỉ riêng `window==90`).
`run()` không còn nhận `coins=COINS` làm mặc định cố định — universe giờ đọc
từ `self.config.coins`, cho phép operator đổi bộ coin theo dõi qua `.env`
mà không sửa code.

**`learning/session_breakout_lab.py`**: `SessionBreakoutLab.__init__` nhận
thêm `config` (mặc định `SESSION_BREAKOUT_LAB`). `paired_evidence()` nhận
`config` thay vì `draws=2000` mặc định cứng. Mọi ngưỡng trong `run()`/
`_finish()` (gates, giới hạn mẫu, giới hạn query) đọc từ `self.config` —
bao gồm việc hợp nhất "gates dict hiển thị" với "điều kiện gate thực thi"
thành cùng một nguồn như đã nêu ở phần Vấn đề.

**`.env.example`**: thêm 3 nhóm biến mới tương ứng mục 1.3 (đã merge trước
đó nhưng chưa có trong `.env.example` — bổ sung luôn ở đây cho đủ) và mục
2.1 — tổng 27 biến mới (298 → 325). Mọi ngưỡng MẪU TỐI THIỂU của
`SessionBreakoutLabConfig` dùng `max(NGƯỠNG_CŨ, os.getenv(...))` — operator
chỉ có thể SIẾT CHẶT hơn qua `.env`, không thể vô tình làm yếu bằng chứng
thống kê cần thiết so với thiết kế ban đầu.

### Không thay đổi ở mục 2.1

Không đổi công thức thống kê, không đổi giá trị ngưỡng mặc định (chỉ chuyển
vị trí khai báo), không đổi `ta_engine.py`/`confluence_ratio`, không đổi bất
kỳ entry/exit policy hay signal/score nào đang chạy. Không đổi hành vi của
`MacroCorrelation`/`SessionBreakoutLab` khi được gọi không truyền `config`
(dùng singleton mặc định, giá trị y hệt hardcode cũ).

### Kiểm định mục 2.1

Do sandbox không có sẵn `aiohttp`/`ccxt`/`lightgbm`/`pandas-ta-classic`
(không tự ý cài thêm gói), đã tạo stub tối thiểu cho `aiohttp`/`ccxt`/
`loguru` (không stub `pandas_ta`/`lightgbm` — quá phức tạp để giả lập đáng
tin cậy) để có thể **chạy thật** (không chỉ `py_compile`) toàn bộ test có
sẵn của 2 module:

- `tests/test_macro_correlation.py`: **10/10 test gốc pass thật** sau khi
  sửa, gồm cả các test có phép tính số thực (correlation ≈ 1 trên dữ liệu
  dựng sẵn, phát hiện sign-flip, validate coin ngoài universe).
- `tests/test_session_breakout_lab.py`: **12/12 test gốc pass thật** sau
  khi sửa, gồm cả test thống kê (statistical gate cụm theo ngày), test ORB/
  Fibonacci filter, và test "rerun không thể đổi winner đã chọn".
- Thêm 9 test mới (5 cho `MacroCorrelationConfig`, 4 cho
  `SessionBreakoutLabConfig`): giá trị mặc định hợp lệ, các ràng buộc chéo
  mới trong `validate()` từ chối đúng input sai, và xác nhận `run()` dùng
  đúng `self.config.coins` thay vì hằng số cố định (test bằng một universe
  KHÁC mặc định, không chỉ test giá trị mặc định trùng hợp đúng).
- Chạy lại toàn bộ `python -m unittest discover -s tests`: **388 test được
  thu thập, 371 pass thật, 12 skip có điều kiện, đúng 5 lỗi — cả 5 đều là
  môi trường thiếu `pandas-ta-classic`/`lightgbm`/aiohttp-WebSocket sâu hơn
  mức đã stub, không liên quan file nào sửa ở mục 2.1** (đối chiếu từng lỗi
  với file nguồn: `predictor_model.py`→`ta_engine.py` cần `pandas_ta`,
  `learning/trainer.py` cần `lightgbm`, `live_prices.py` cần
  `aiohttp.ClientError`/WebSocket đầy đủ — không file nào trong số này bị
  đụng tới ở mục 2.1).
- `python -m py_compile` sạch trên toàn bộ `.py` trong repo.
- Không chạy được `pytest` đầy đủ như CI thật (thiếu dependency trong môi
  trường kiểm thử này) — **CI Windows/Linux đầy đủ dependency vẫn cần chạy
  xanh trước khi merge**, đây chỉ là xác nhận cục bộ tối đa có thể.

### Còn để ngỏ, không thuộc phạm vi mục 2.1

- Mục 2.2 (lệnh CLI tổng quan `learning_cli.py overview`) chưa làm ở đây,
  xem mục 2 bên dưới.
- Chưa kiểm chứng bằng dữ liệu vận hành thật rằng các ngưỡng mặc định (giữ
  nguyên từ code cũ) là mức phù hợp — mục 2.1 chỉ đảm bảo chúng ĐỔI ĐƯỢC dễ
  dàng hơn, không đánh giá lại bản thân các con số.


## 2. Mục 2.2 — lệnh CLI tổng quan

### Vấn đề

`learning_cli.py` có 34 lệnh, trong đó nhiều lệnh dạng `*-status` riêng lẻ
(`active-learning-status`, `drift-status`, `feedback-status`,
`forward-trial-status`, `learning-efficacy-status`,
`macro-correlation-status`, `model-governance-status`,
`paper-repair-status`, `policy-status`...). Phải nhớ chạy nhiều lệnh riêng
mới biết toàn cảnh hệ thống đang ở đâu.

### Thay đổi hướng tiếp cận so với đề xuất ban đầu

Đề xuất ban đầu (prompt cải thiện hệ thống) là thêm một lệnh MỚI
`learning_cli.py overview`. Trong lúc đọc code để làm việc này, phát hiện
lệnh `status` (đã có sẵn từ trước) **thực ra đã làm đúng việc này một phần**
— nó đã gộp sẵn `paper_tracker`, `economic_shadow`, `entry_policy_lab`,
`outcome_factory`, `regime_evaluation` vào cùng một payload. Tạo thêm một
lệnh `overview` riêng sẽ trùng lặp phần lớn logic gộp đã có, đúng loại
"sinh thêm bề mặt thay vì hợp nhất" mà bản thân đề xuất Phase 3 (mục 3.1)
đang muốn tránh ở chỗ khác.

**Quyết định: mở rộng trực tiếp lệnh `status` hiện có** thay vì tạo lệnh
mới, thay vì đề xuất ban đầu. Đây là thay đổi so với kế hoạch đã đưa ra lúc
đầu — ghi lại rõ ở đây cùng lý do, không âm thầm đổi.

### Thay đổi

`learning_cli.py`: lệnh `status` giờ có thêm 12 mục mới trong payload JSON,
mỗi mục gọi lại ĐÚNG hàm/method mà lệnh `*-status` gốc tương ứng đã dùng
(không viết lại logic tổng hợp mới):

| Mục mới trong `status` | Gọi lại đúng hàm của lệnh |
|---|---|
| `feedback` | `feedback-status` |
| `active_learning` | `active-learning-status` |
| `drift` | `drift-status` |
| `forward_trial` | `forward-trial-status` |
| `learning_efficacy` | `learning-efficacy-status` |
| `macro_correlation` | `macro-correlation-status` |
| `model_governance` | `model-governance-status` |
| `paper_repair` | `paper-repair-status` |
| `policy_governance` | `policy-status` |
| `session_breakout_lab` | `session-breakout-lab --latest` |
| `execution_lab` | `execution-lab --latest` |
| `meta_label` | `meta-status` |

`feedback` và `active_learning` dùng CHUNG một lần gọi `load_latest_feedback()`
(trước đây 2 lệnh CLI riêng gọi cùng hàm này 2 lần độc lập — ở đây gọi 1 lần,
tách 2 phần của cùng kết quả).

Mỗi mục mới (trừ `feedback`/`active_learning`) được bọc qua helper `_safe()`
— tự bắt `Exception`, trả về `{"status": "error", "error": "..."}" thay vì
làm sập toàn bộ `status`, để một subsystem lỗi (vd bảng chưa tồn tại trên
cài đặt rất mới) không làm mất luôn phần còn lại của bức tranh tổng quan.

Vẫn giữ nguyên toàn bộ 34 lệnh cũ (bao gồm mọi lệnh `*-status` riêng lẻ) —
`status` chỉ được BỔ SUNG, không có lệnh nào bị xoá hay đổi hành vi.

### Không thay đổi ở mục 2.2

Không đổi bất kỳ hàm `status()`/`load_latest_*()` nào đã có — chỉ gọi lại
nguyên vẹn. Không đổi 5 mục đã có sẵn trong payload `status` từ trước
(`paper_tracker`, `economic_shadow`, `entry_policy_lab`, `outcome_factory`,
`regime_evaluation`). Không đổi bất kỳ lệnh `*-status` riêng lẻ nào — vẫn
hoạt động y hệt, độc lập với `status`.

### Kiểm định mục 2.2

- Chạy THẬT (subprocess, không mock) `learning_cli.py status` trên một
  database HOÀN TOÀN RỖNG (tình huống dễ vỡ nhất — cài đặt mới, chưa có bảng/
  dữ liệu nào): **exit code 0, không lỗi, cả 12 mục mới đều có mặt và đều
  trả về trạng thái "chưa chạy" hợp lệ (`not_run`/`no_report`/
  `not_initialized`/`not_started`) — không mục nào rơi vào nhánh
  `_safe()` bắt lỗi.**
- Thêm `tests/test_learning_cli_status.py` (2 test mới, chạy subprocess
  thật trên DB tạm, không mock): xác nhận đủ 17 mục (5 cũ + 12 mới) có mặt,
  và không mục nào mới thêm bị rơi vào trạng thái lỗi bị `_safe()` nuốt trên
  DB rỗng.
- Chạy lại toàn bộ `python -m unittest discover -s tests`: **390 test được
  thu thập (388 + 2 mới), 373 pass thật, 12 skip, đúng 5 lỗi môi trường
  giống hệt trước (không liên quan `learning_cli.py`)**.
- `python -m py_compile` sạch trên toàn bộ `.py` trong repo.

### Còn để ngỏ, không thuộc phạm vi mục 2.2

- Hai giá trị `status: null` xuất hiện ở `paper_repair`/`meta_label` trên DB
  rỗng — đây là hành vi VỐN CÓ của `recovery_status()`/`MetaLabelTrainer.status()`
  từ trước (không phải lỗi do mục 2.2 gây ra), chỉ lộ rõ hơn khi gộp chung
  vào một bức tranh tổng quan. Không sửa ở đây vì ngoài phạm vi.
- Phase 3 (hợp nhất governance kernel, tách `config.py`, dọn changelog,
  chính sách khai tử lab) chưa bắt đầu — theo đúng nguyên tắc đã đặt ra:
  Phase 3 chỉ bắt đầu sau khi Phase 1 VÀ Phase 2 đã merge và test xanh.


## 3. Alpha.21.7 — hoàn thiện 2.1 và cắt gọn có đối chiếu

### Thay đổi

- Một implementation session lab trong `learning/`; root là shim import tương thích.
  Giữ keyword `draws` của `paired_evidence` cho các caller cũ.
- Hợp nhất mẫu config vào `.env.example`, bỏ file `env.example` trùng 450 dòng.
  Không sửa `.env` của người vận hành.
- CLI macro dùng universe cấu hình khi không truyền `--symbols`; thêm tập asset
  cho các provider đã có, giữ identity/ticker trong registry. Validate config inject,
  giới hạn minimum pairs theo calendar window và từ chối window không được cấu hình.
- Session config có band Fibonacci mặc định .382/.618; seed, alpha, midpoint,
  ORB timeframe và sampling mặc định giữ nguyên. SQL LIMIT dùng bind parameter.
- Selection lưu đầy đủ lab config, regime config, cost, policy và plan như snapshot;
  resume dùng snapshot, không dùng environment mới. Không thay experiment key khi
  đổi config và không mở lại kết quả đã chốt. Snapshot thiếu trường/calendar khác
  bị chặn trước replay. Legacy selection dở thiếu snapshot được giữ nguyên và báo
  `blocked_missing_config_snapshot`; không giả định holdout cũ chưa từng được đọc.
- Cache history session chỉ sống trong một lần run và được dọn cả khi exception.
- Rolling macro tiến con trỏ cửa sổ thay vì quét toàn bộ lịch sử; giữ cùng sample
  và NumPy reduction. Report lưu config; run ID macro phân biệt config thực dùng.

### Giữ nguyên / phạm vi

Giữ mặc định các ngưỡng hiện hành, công thức thống kê, chia research/holdout, purge,
seed và one-shot selection. Không thay signal/score/confluence, model features,
entry/exit, capital, lịch chạy scanner hoặc schema DB. Config tùy chỉnh nay có
hiệu lực trên CLI thật; điều đó có thể đổi kết quả nghiên cứu theo chủ ý operator.
Không thêm tự động promote và không chạy lab trên DB thật trong quá trình nâng cấp.
Chưa triển khai overview hoặc bất kỳ phần Phase 3 nào.

### Kiểm định

Test đường CLI bằng environment khác mặc định, root import tương thích, band/gate,
bootstrap block dài hơn horizon, crash/resume sau thay đổi config và regime,
legacy/incomplete snapshot, one-shot rerun, validation, và rolling tương đương
chính xác trên dữ liệu có gap/close âm. Local: 454 test Python (66 subtests),
7 test JavaScript pass; 108 file Python compile sạch; hai CLI và VERSION.txt khớp.
CI Linux/Windows được ghi trong PR theo đúng commit.
Benchmark offline dữ liệu tổng hợp, median 5 lần, Python 3.12: rolling 520 phiên
nhanh hơn 1.35–1.47x; 2.000 phiên nhanh hơn 2.25–2.51x, output bằng nhau chính xác.
Đây chỉ là phép tính rolling; chưa phải tăng tốc scanner hay đo RAM production.


## 4. Alpha.21.8 — mục 2.2: bảng overview

- Thêm `learning_cli.py overview` với 10 dòng: dataset/status, active learning,
  drift, feedback, forward trial, learning efficacy, macro correlation,
  model governance, paper repair và policy governance; hỗ trợ `--json`.
- Gọi lại status reader/cache hiện có, chia sẻ một lần đọc feedback. Không chạy
  lab, collect, train, repair hay promote. Constructor hiện có có thể khởi tạo
  bảng còn thiếu; không cam kết DB read-only cưỡng chế.
- Giữ trạng thái nguồn, lỗi từng dòng được cô lập (kể cả import lỗi); chỉ hiển thị
  loại exception. Không tự đánh giá lại gate hoặc gắn stale bằng ngưỡng mới.
- Thời điểm UTC lấy từ report/state đã lưu; không dùng thời điểm đọc policy
  hoặc ngày bắt đầu trial làm thời điểm cập nhật. Dataset không có timestamp
  cập nhật đáng tin cậy thì để trống. `reported` không phải kết luận health.
- Giữ nguyên mọi lệnh status cũ và định dạng JSON của chúng. Không thay signal,
  score/confluence, entry/exit, model, vốn hay logic nghiên cứu/holdout.
- Phiên bản tiếp tục đọc duy nhất từ VERSION.txt. Không bắt đầu Phase 3.

Kiểm định: 5 test mới kiểm tra đường CLI thật, parser cũ, cache dùng lại, timestamp,
thiếu dữ liệu, lỗi riêng lẻ và không chạy research/publish. Local: 459 test Python
(66 subtests), 7 test JavaScript pass; 110 file Python compile sạch, hai CLI khớp
VERSION.txt. CI được cập nhật theo commit trong PR. Lệnh trả 0 nếu tạo được bảng; consumer JSON phải
kiểm tra trạng thái từng dòng.

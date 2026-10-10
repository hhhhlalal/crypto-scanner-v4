# P4 — Data integrity / Alpha.28

Nền triển khai: Alpha.27 / P3 đã merge ở main `73411f5c080f2e43dab1900917ccc35c64f66d4a`.
P3 đã qua cả 5 job CI. P4 giữ paper-only, single-entry, không DCA và các risk gate hiện hành.

## Đã triển khai

| Hạng mục | Thay đổi và hành vi |
|---|---|
| Missingness direction model | Feature thiếu/không hữu hạn/boolean không còn tự biến thành số 0. Feature flow chưa có nguồn trả `None`; số 0 hợp lệ vẫn là 0. |
| Schema model | Contract `direction-native-missing-v2`, policy `native_nan`, hash và thứ tự feature trong metadata. Model legacy tiếp tục xử lý missing bằng 0; contract không tương thích bị từ chối. |
| Dataset | Lưu schema version và danh sách feature thiếu; giữ exchange, timeframe, nguồn/research flag; loại JSON hỏng và schema chưa hỗ trợ, thống kê lý do loại. |
| Training | Candidate mới lưu schema, tỷ lệ thiếu từng feature và số mẫu theo schema. Incumbent/backtest dùng đúng missingness contract của model đang được đánh giá. |
| Cache OHLCV | Không tái sử dụng nến chưa đóng hoặc nến thuộc tương lai so với cutoff được yêu cầu. |
| Ticker/funding | Snapshot hết TTL không được trả lại khi refresh lỗi và không được làm mới tuổi giả. |
| Nguồn giá | Mark/last từ collector giữ timestamp nguồn; không gắn thời điểm scan mới lên dữ liệu giá cũ. |
| Định danh dataset | Chống trùng theo exchange/symbol/timeframe/side/thời điểm, chuẩn hóa alias Binance và hậu tố settlement. Áp dụng cho active learning và paper holdout. |
| PSI | Phát hiện thay đổi khi reference hằng hoặc thay đổi tỷ lệ missing; cohort rỗng báo không có bằng chứng. Đây là utility chẩn đoán, chưa thêm cơ chế tự promote theo PSI. |
| Archive/retention | Snapshot SQLite được kiểm chứng trước khi xóa raw history; backup lỗi thì retention rollback. Ledger và lịch sử phụ thuộc vị thế đang mở vẫn được bảo vệ như P2. |

Schema migration chỉ thêm cột nullable. Dữ liệu legacy đã ghi số 0 thay cho missing
không thể tự khôi phục giá trị ban đầu. Không tự train/promote model khi nâng phiên bản.
Economic/payoff model vẫn giữ numeric contract riêng; native-missing trong P4 áp dụng
cho direction model. Không suy diễn rằng toàn bộ nguồn sentiment/OI/news đã có provenance đầy đủ.

Collector chính yêu cầu timestamp nguồn rõ ràng cho mark/last. Custom bundle cũ không
có các trường provenance vẫn giữ fallback P2 để tương thích. Khi API lỗi, việc giảm số
setup vì thiếu dữ liệu là hành vi có chủ ý; không biến cache cũ thành dữ liệu mới.

## Archive, kiểm chứng và dọn dữ liệu

Chạy từ thư mục dự án với môi trường Python đã cài dependencies. Ví dụ PowerShell:

```powershell
python learning_cli.py archive-data --db D:\crypto_scanner\data\learning.db --directory D:\crypto_archives
python learning_cli.py verify-archive --directory D:\crypto_archives\SESSION_ID
python learning_cli.py archive-prune --db D:\crypto_scanner\data\learning.db --directory D:\crypto_archives --days 30
```

- `archive-data` mở nguồn read-only, không khởi tạo/migrate LearningStore.
- Mỗi lần tạo một thư mục mới, không ghi đè archive cũ. Dùng đường dẫn `directory`
  trong JSON kết quả để thay `SESSION_ID` khi verify.
- SQLite backup API bao gồm dữ liệu đã commit trong WAL. Snapshot chuyển sang
  journal mode DELETE, là một file database độc lập.
- Manifest lưu SHA-256 database, schema hash, số hàng mỗi bảng, version ứng dụng/SQLite
  và thời điểm tạo. Verify kiểm tra checksum, `integrity_check`, schema và row counts;
  từ chối WAL/journal không rỗng nằm ngoài checksum. Manifest là kiểm tra tính toàn vẹn,
  không phải chữ ký chống giả mạo.
- `archive-prune` chỉ xóa raw history đủ cũ và không bị pin. Giữ ledger, snapshot học,
  vị thế đang mở, dữ liệu chờ repair và label chưa hoàn tất. Vị thế orphan khiến cleanup
  bỏ qua theo chính sách P2.
- API `vacuum_old_data` cũng bắt buộc archive trước xóa; mặc định lưu ở `archives`
  cạnh database. `learning_metadata.last_retention_archive` ghi archive tương ứng.
- Giữ writer reservation từ trước backup đến hết delete để chặn ghi xen giữa hai bước.
  Nếu backup/verify/delete lỗi, transaction xóa rollback. Archive thành công vẫn tồn tại
  nếu bước delete sau đó lỗi; file thất bại không có success manifest.

**Dừng scanner trước khi chạy archive-prune trên database lớn.** Full backup cần thêm
không gian tương đương database và có I/O đáng kể; writer reservation có thể làm worker
khác chờ. Ngân sách 120 giây áp dụng bước backup, không phải toàn bộ integrity/counts.
Chưa tự nén, tự xóa archive cũ hoặc chạy SQLite VACUUM; người vận hành kiểm tra dung
lượng trước. Đây là cơ chế bảo toàn bằng chứng trước cleanup, không cam kết giảm kích
thước file SQLite ngay lập tức.

Khôi phục: verify archive rồi copy `snapshot.db` sang một đường dẫn database mới khi
scanner đã dừng; giữ bản đang dùng để đối chiếu. Archive không bao gồm model weights,
`.env`, tape bên ngoài database hoặc dependencies. Muốn tái lập thí nghiệm cần giữ cả
checkout đúng version, cấu hình và các artifact đó. Không ghi đè database đang mở.

## Forward trial và governance

P4 đổi mã engine nên trial đã đóng băng fingerprint từ version trước sẽ từ chối chạy
với engine mới. Đây là gate bảo vệ tính nhất quán. Kiểm tra `forward-trial-status` và
`model-governance-status`; giữ audit trial cũ, dừng trial cũ và đăng ký cặp trial mới
bằng CLI hiện hành. Không sửa fingerprint trực tiếp hay bỏ gate để tiếp tục trial cũ.

## Kiểm chứng

33 regression cases mới kiểm tra cutoff OHLCV, cache lỗi, timestamp nguồn, missingness,
schema/predictor/dataset, PSI, identity theo venue, snapshot WAL, tampering/sidecar,
rollback retention, writer reservation và CLI archive không migrate nguồn. Mẫu cũ thiếu
scope được chống trùng bảo thủ dù đứng trước hay sau mẫu có scope; NaN/NA không biến
thành tên sàn giả. Lookup duplicate dùng set thay vì quét lại toàn bộ mẫu đã thấy.

```powershell
python -m pytest tests/test_p4_data_integrity.py -q
python -m pytest tests/ -q
node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js
```

Kết quả đầy đủ và trạng thái CI ghi trên PR. Sandbox local có giới hạn `/proc/<pid>/stat`
ở test SIGKILL của service runtime; CI Linux là nơi kiểm chứng hành vi process này.
Không dùng test offline để kết luận lợi nhuận hay latency thực tế.

## Chưa làm / điều kiện nâng tiếp

| Hạng mục | Việc còn lại |
|---|---|
| Máy vận hành | Audit DB thực, dung lượng archive, latency p50/p95/p99 trên Windows/Oracle và thời gian maintenance. Chưa chạy cleanup trên dữ liệu người dùng. |
| Provenance toàn nguồn | Chuẩn hóa event/receive/as-of cho sentiment, news, funding, OI và economic context; thống kê coverage theo nguồn. |
| Economic/payoff missingness | Contract/candidate mới riêng, benchmark calibration và locked holdout trước khi thay model hiện hành. |
| Archive mở rộng | Incremental/compression, retention archive có chính sách rõ ràng, bộ artifact tái lập gồm model/config/tape. |
| P5 | Nghiên cứu breakout-retest, sweep/reclaim và order-flow theo regime; so baseline sau phí/spread/slippage, walk-forward và paper forward holdout khóa. |
| P6–P7 | Adaptive candidate/champion có gate; dashboard/PWA, sau đó mới đánh giá Windows/APK. |

Sau khi giao P4, báo rõ đã làm/chưa làm và hỏi người dùng trước khi bắt đầu P5.

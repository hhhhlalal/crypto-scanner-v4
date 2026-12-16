# R8 — Hiệu năng hạ tầng paper (giai đoạn A · nhiệm vụ 3)

Nền: main `6a1817e` (đã có #162). Chỉ paper/replay trên SQLite tạm; không kết nối sàn,
không dùng khóa hay cơ sở dữ liệu vận hành. Không đổi tham số chiến lược, giới hạn rủi ro,
single-entry, không DCA.

## Cách đo

`benchmarks/r8_paper_pipeline.py` phát lại một luồng tổng hợp có định (seed 8, 20 symbol,
một setup mỗi 25 sự kiện, sự kiện cách nhau 50 ms). Mỗi sự kiện đi đúng đường của replay
có cấp vốn: `register_replay_setup` (đủ quy tắc hợp đồng R9 và độ sâu) hoặc
`update_with_live_prices`, rồi `snapshot` danh mục.

- Độ trễ p50/p95/p99 cho cả sự kiện, đường quote, snapshot và đăng ký setup.
- Throughput (sự kiện/giây).
- Số câu lệnh và số kết nối SQLite, đếm bằng trace callback.
- RAM đỉnh (RSS) của một tiến trình con riêng cho mỗi kích thước.
- Hash trạng thái tài chính: vị thế, giao dịch, sổ cái, đỉnh vốn, số dư/vốn, đếm quyết định.
  Kiểm tra lại sau khi mở lại cơ sở dữ liệu (khởi động lại) và sau khi tính lại toàn bộ
  luồng vào cơ sở dữ liệu mới.

```bash
python benchmarks/r8_paper_pipeline.py --repo <checkout main> --events 1000 10000 100000
python benchmarks/r8_paper_pipeline.py --reuse-connections --events 1000 10000 100000
python benchmarks/r8_paper_pipeline.py --events 10000 --profile 25   # tìm nút thắt
```

Kết quả thô: `docs/benchmarks/r8-local.json`. Máy đo: Linux x86_64, 4 CPU, Python 3.13,
không có tải khác khi đo. Lần 100k trước khi sửa chạy không có bước tính lại (mất 15 phút); một lần đo trước đó đã xác nhận tính lại khớp.

## Nút thắt (xác định trước khi sửa)

1. **Mở và đóng kết nối SQLite.** Mỗi sự kiện mở 2,2 kết nối. Mỗi lần mở chạy 4 PRAGMA
   và đọc lại schema 78 đối tượng (~0,35 ms), rồi đóng. Với cProfile ở 10k sự kiện, phần
   này chiếm phần lớn thời gian của snapshot và đường quote; câu SQL thuần còn nhỏ.
2. **Truy vấn sổ cái chậm dần theo số dòng.** Ở 100k, snapshot p50 tăng từ ~2,4 ms lên
   ~6,4 ms. Đo từng câu SQL ở 3k so với 30k sự kiện:
   - `trade_outcomes` (CTE `entries`): 0,078 → 0,255 ms.
   - `coverage_start_ms` (tìm `opening_balance`): 0,011 → 0,029 ms, khoảng 6 lần mỗi sự kiện.
   - Các câu `SUM` số dư sổ cái: 0,027 → 0,077 ms.

   Phần lớn số dòng tăng là bút toán `REJECT` của cơ hội bị từ chối (662 trên 40k sự kiện,
   so với 6 giao dịch). Chỉ mục cũ chỉ có `(account_id, occurred_at_ms)` và `(paper_trade_id)`.

## Thay đổi

| Thay đổi | File | Ảnh hưởng kết quả tài chính |
|---|---|---|
| `LearningStore(..., reuse_connections=True)` (sqlite-reuse-v1): mỗi luồng giữ tối đa 4 kết nối rỗi đã kết thúc transaction. Mỗi `_connect` vẫn là một transaction riêng, commit hoặc rollback như cũ. Kết nối lỗi giữa transaction hoặc đổi `row_factory` bị bỏ, không giữ lại. `close()` đóng hết. | `learning/store.py` | Không. Mặc định tắt. |
| Replay có cấp vốn bật dùng lại kết nối, và luôn đóng store khi nhánh kết thúc, kể cả khi lỗi (Windows khóa file đang mở). | `learning/research/economic_portfolio.py` | Không. Hash replay giống hệt. |
| Chỉ mục `(account_id, kind, leg, occurred_at_ms)` trên sổ cái paper. `CREATE INDEX IF NOT EXISTS`, cơ sở dữ liệu cũ tự có khi mở. | `learning/portfolio/account_ledger.py` | Không. Chỉ đổi cách SQLite tìm dòng. |

Đã thử và bỏ: tắt checkpoint khi đóng (chậm gấp 2), giữ một kết nối "neo" mở (không nhanh
hơn), viết lại `trade_outcomes` bắt đầu từ giao dịch đã `SETTLE` (chậm hơn: 0,55 so với
0,40 ms ở 40k, kết quả như nhau). Không bỏ dòng `REJECT` khỏi truy vấn vì đó là đổi logic.

## Trước và sau

| Sự kiện | Nhánh | sự kiện/s | sự kiện p50 / p95 / p99 (ms) | quote p50 / p95 / p99 (ms) | snapshot p50 / p95 / p99 (ms) | câu lệnh SQL/sự kiện | kết nối/sự kiện | RAM đỉnh (MB) |
|---|---|---|---|---|---|---|---|---|
| 1,000 | trước | 197 | 4.85 / 7.74 / 19.73 | 2.53 / 4.64 / 17.42 | 2.30 / 2.54 / 2.71 | 61.7 | 2.18 | 90.1 |
| 1,000 | sau | 697 | 1.25 / 1.93 / 11.09 | 0.55 / 1.00 / 10.46 | 0.69 / 0.82 / 1.02 | 53.0 | 0.00 | 91.7 |
| 10,000 | trước | 189 | 4.97 / 8.44 / 10.82 | 2.46 / 4.34 / 8.35 | 2.52 / 3.64 / 4.60 | 61.0 | 2.15 | 95.4 |
| 10,000 | sau | 619 | 1.54 / 2.18 / 3.46 | 0.60 / 0.98 / 2.33 | 0.93 / 1.24 / 1.41 | 52.4 | 0.00 | 97.9 |
| 100,000 | trước | 107 | 9.19 / 13.94 / 20.24 | 2.67 / 4.51 / 11.25 | 6.42 / 10.30 / 12.02 | 60.9 | 2.16 | 143.2 |
| 100,000 | sau | 197 | 5.08 / 8.60 / 11.47 | 0.68 / 1.03 / 5.29 | 4.34 / 7.56 / 8.11 | 52.3 | 0.00 | 147.0 |

| Sự kiện | Hash trạng thái trước | Hash trạng thái sau | Trùng | Khởi động lại khớp (trước/sau) | Tính lại khớp (trước/sau) |
|---|---|---|---|---|---|
| 1,000 | `d5847665b870addf` | `d5847665b870addf` | có | True / True | True / True |
| 10,000 | `31df1aaf001260e7` | `31df1aaf001260e7` | có | True / True | True / True |
| 100,000 | `acfa57dec949aca6` | `acfa57dec949aca6` | có | True / True | None / True |

Dùng lại kết nối bỏ hết việc mở kết nối (2,2 → 0 mỗi sự kiện) và nhanh gấp 3,2–3,5 lần ở
1k và 10k. Ở 100k chỉ nhanh gấp 1,8 lần: snapshot p50 vẫn tăng từ 0,93 ms (10k) lên 4,34 ms
(100k) vì nút thắt 2. Chỉ mục mới xử lý một phần nút thắt này. RAM gần như không đổi
(+2 đến +4 MB cho tối đa 4 kết nối giữ lại).

Hash trạng thái giống hệt ở mọi kích thước, nên số dư, vị thế, giao dịch, đỉnh vốn và mọi
quyết định (mở, đóng, chặn, từ chối) không đổi. Replay có cấp vốn trên fixture của
test: 2,54 s → 1,25 s, hash `82fd2c25…` giống hệt. Hai bộ kiểm tra độc lập của Agent 2:
`a2_phase_a_audit` 0/112 sai, `a2_money_audit` 65/65 đạt. Toàn bộ test: 2137 passed.

## Rủi ro còn lại và đề xuất

- **Dịch vụ live chưa bật dùng lại kết nối.** Chỉ replay bật. Dịch vụ live dùng nhiều
  luồng (executor ghi, luồng snapshot), và một kết nối giữ file mở lâu; cần thử riêng trên
  paper live với Windows trước khi bật. Đề xuất làm thành một việc riêng, chờ quyết định.
- **Truy vấn sổ cái vẫn lớn dần.** Chỉ mục giảm `coverage_start_ms` khoảng 8 lần, nhưng
  `trade_outcomes` và các câu `SUM` vẫn quét theo tài khoản. Hướng xử lý triệt để là bảng số
  dư cộng dồn hoặc snapshot định kỳ, cần đổi schema và đối soát; đề xuất làm riêng sau khi
  có số liệu live.
- **Luồng đo là tổng hợp.** Phân bố sự kiện thật (nhiều symbol, nhiều setup hơn) có thể
  đổi tỷ lệ giữa các nút thắt. Script có `--symbols` và `--setup-every` để đo lại.
- Một kết nối được dùng lại giữ mọi PRAGMA hay bảng tạm mà code tự đặt trên nó. Trong
  `learning/` chỉ có bảng tạm `retained_contracts` của retention: nó được xóa cuối
  transaction, và khi lỗi thì transaction rollback và kết nối bị bỏ, không giữ lại. Retention
  không chạy trong replay. `research_cohort` dùng kết nối chỉ đọc riêng.

# Review độc lập PR #120 (Agent 2, đợt 1, R1a: không mất ngày lỗ khi thiếu funding)

**Kết luận: REQUEST_CHANGES** (không có P0; có 2 lỗi P1 cần sửa trước khi dùng báo cáo rule/trend để chọn chiến lược)

| Mục | Giá trị |
|---|---|
| Repo | hhhhlalal/crypto-scanner-v4 |
| PR | #120, nhánh `fix/a2-r1a-funding-coverage` |
| SHA đã xét | `d20dc30` (commit `6e4dd85` và `d20dc30`) |
| Gốc | `a4b8e1b` (merge #119) |
| Trạng thái | **Đã merge vào main** tại `ad6ab12` trước khi review xong. Các yêu cầu sửa dưới đây cần PR tiếp theo nhắm vào main |
| Tiêu chí | `docs/reviews/crypto-scanner-v4-giao-viec-hai-agent.md` mục "Agent 2 · R1a", `crypto-scanner-v4-bo-sung-sau-pr-115.md` mục R1 |
| Người review | Claude (thread review độc lập), không sửa nhánh của Agent 2, không đăng lên GitHub, không merge |

## 1. Tóm tắt

PR sửa đúng lỗi gốc: một ô funding trống ở mã **không giữ** không còn xóa ngày lỗ, và ô trống ở mã **đang giữ** không còn bị tính bằng 0 mà thành `PENDING_DATA`. Tôi tái hiện độc lập được trước/sau trên cùng dữ liệu. Không thấy look-ahead mới, chọn tham số vẫn chỉ dùng in-sample.

Hai vấn đề chặn:

- **P1-1.** Đường dữ liệu thật (`load_panel`) vẫn coi kỳ cuối của kho funding là "đã biết" dù thiếu một kỳ thanh toán, và tính kỳ thiếu đó bằng 0. Kỳ này không được đánh dấu chờ, nên cơ chế mới của PR không bao giờ bắt được nó. Chuyện này xảy ra ở mỗi ranh giới file funding hằng tháng, trên mọi mã.
- **P1-2.** Với dữ liệu thật đúng hình dạng repo đang thu (nến ngày cập nhật hằng ngày, funding theo file tháng), `rule-research` luôn trả `PENDING_DATA` cho mọi họ chiến lược. Không có cách nào trong CLI để ra kết luận trên phần dữ liệu đã đủ. Cùng dữ liệu đó, `trend-research` lại ra `NO_GO`. Về thực chất, chức năng đánh giá bị vô hiệu ở trạng thái dữ liệu thông thường.

## 2. Phạm vi đã kiểm tra

- Đọc toàn bộ diff (`learning/rule_portfolio.py`, `learning/trend_research.py`, `learning/paper_backtest_reconcile.py`, hai file docs, hai file test).
- Đọc các module phụ thuộc và nơi gọi: `load_panel`, `apply_settlements`, `selection_slice`, `tradable_panel`, `learning_cli.py` (`rule-research`, `trend-research`, `rule-paper`), `learning/rule_paper.py` (render), `paper_backtest_reconcile.reconcile`.
- Tự viết 7 script kiểm tra trong thư mục tạm, chạy trên worktree tách riêng ở `d20dc30` và ở gốc `a4b8e1b`. Script lưu tại `crypto-scanner-prs/reviews/pr120-checks/`.
- Dữ liệu thật: 20 mã trong `paper-momentum/data` (nến ngày 2025-12-01 đến 2026-12-10, funding 8 giờ từ 2026-01-01 08:00 đến 2026-11-30 16:00), nạp vào SQLite tạm qua `LearningStore`.

**Môi trường.** Python 3.13, pandas 3.0.5, numpy 2.5.3 (CI dùng pandas 2.2.3, numpy 2.2.6). Không cài thêm thư viện từ `requirements.txt`.

**Kết quả test.**

- Nhóm liên quan: `test_r1a_funding_coverage`, `test_rule_portfolio`, `test_trend_research`, `test_p02_selection_cutoff`, `test_p03_fillable_prices`, `test_p04_funding_complete`, `test_a2_funding_schedule`, `test_a2_paper_backtest_reconcile`, `test_a2_delisting_settlement`, `test_p04b_shared_equity`. Kết quả: 123 đạt.
- Toàn bộ suite: 1065 đạt, 35 lỗi và 58 lỗi thu thập. Gốc `a4b8e1b` cho đúng cùng 93 ca hỏng (so từng tên). Nguyên nhân là môi trường thiếu `aiohttp` và các thư viện khác, nên PR không gây hồi quy cục bộ.
- 18 test R1a của PR chạy trên mã gốc: cả 18 hỏng, đúng như mong đợi.
- **CI Linux/Windows trên GitHub: chưa xác minh được từ phiên này** (không có quyền đọc API của repo).

## 3. Xác nhận phần đã đúng

`t0_original_bug.py`: tsmom 20 ngày, chia tại ngày 200, cú sốc −40% ở ngày 310.

| Trường hợp | Gốc `a4b8e1b` | PR `d20dc30` | Mong đợi |
|---|---|---|---|
| Đủ dữ liệu | NO_GO, 199 kỳ, −14,1759% | NO_GO, 199 kỳ, −14,1759% | giữ |
| Thiếu funding B (không giữ) ngày 310 | **GO, 198 kỳ, +7,1452%** | NO_GO, 199 kỳ, −14,1759% | khớp đối chứng ✓ |
| Thiếu funding A (đang giữ) ngày 310 | **GO, 198 kỳ, +7,1452%** | PENDING_DATA, 199 kỳ, 1 kỳ chờ | chặn GO, giữ biến động giá ✓ |

Cũng đã kiểm tra đạt:

- SHORT nhận funding.
- Funding 0 là dữ liệu đã biết.
- Nhiều mã chỉ tính mã đang giữ.
- Tín hiệu carry tách khỏi funding thanh toán.
- Thêm dữ liệu tương lai không đổi các dòng trước (tiền tố bất biến).
- Kỳ chờ in-sample chặn chọn tham số (`chosen_params = None`).
- Ca dương trên dữ liệu đủ vẫn ra `GO`.

## 4. Phát hiện

### P1-1 · `load_panel` tính kỳ funding cuối kho bằng 0 cho phần chưa công bố, và không đánh dấu chờ

**Vị trí.** `learning/rule_portfolio.py`, `load_panel`, dòng:

```python
funding.loc[funding.index >= last, symbol] = np.nan  # not archived yet
```

Dòng funding `t` là tổng các kỳ trong `(open_t, open_{t+1}]`. Thanh `t` có `open_t < last` nhưng `open_{t+1} > last` chỉ chứa một phần các kỳ của nó. Phần còn lại (chưa công bố) được cộng như 0, và dòng đó được coi là "đã biết". `simulate` chỉ đánh dấu chờ khi ô là NaN, nên cơ chế R1a không bắt được ô này. Nó vi phạm đúng tiêu chí "Không thay nghĩa vụ chưa biết bằng 0" và câu trong `docs/PAPER_FILLS.md` của PR: "Unknown funding is never charged as zero".

**Tái hiện tổng hợp** (`t2_tail_partial_bar.py`). Funding 8 giờ, +0,1% mỗi kỳ, kho kết thúc lúc 16:00 ngày 4. Kỳ 00:00 ngày 5 nằm ở file tháng sau. Vị thế LONG giữ liên tục.

```
funding per row: 01-01 0.003, 01-02 0.003, 01-03 0.003, 01-04 0.002, 01-05 NaN, 01-06 NaN
simulate row 2 (giữ qua thanh 3): funding -0.002, funding_pending 0, net -0.002
sau khi công bố 00:00 ngày 5:        funding -0.003, funding_pending 0, net -0.003
```

- **Mong đợi:** dòng 2 có `funding_pending = 1` và `net` là NaN cho tới khi kỳ 00:00 được công bố.
- **Thực tế:** dòng 2 được ghi −0,002 như số đã biết. Sau khi có dữ liệu mới, nó tự đổi thành −0,003 mà không có cờ nào báo trước. Khởi động lại sau khi nạp file tháng mới sẽ làm đổi một con số đã báo cáo là chắc chắn.

**Trên dữ liệu thật** (`t5_trend_tail.py`). Ở BTC, dòng 2026-11-29 = 0,00017573 (đủ 3 kỳ). Dòng 2026-11-30 = 0,00008874, chỉ có 08:00 và 16:00. Kỳ 00:00 ngày 2026-12-01 nằm trong file tháng 12 chưa công bố. Dòng 2026-11-29 (giữ qua thanh 11-30) bị tính thiếu một kỳ. Điều này lặp lại ở mọi mã và mọi ranh giới tháng của kho.

**Tác động.** Mỗi lần chỉ thiếu một kỳ trên một thanh, nên khó đổi kết luận. Nhưng nó phá bất biến trung tâm của R1a, làm số liệu đổi khi nạp thêm dữ liệu, và đi thẳng vào `rule-research`, `trend-research`, `paper_backtest_reconcile` (backtest đối chiếu kỳ cuối). Danh sách "Left for R1b" trong `docs/PAPER_FILLS.md` của PR không nhắc trường hợp này.

**Đề xuất sửa.** Đặt NaN cho mọi thanh có `open_{t+1} > last`, thay vì `open_t >= last`, trừ khi lịch hợp đồng (funding-schedule-v1) xác nhận không còn kỳ nào đến hạn trong phần còn lại của thanh. Thêm ca hồi quy như `t2` cho cả trường hợp kho kết thúc đúng 00:00 (khi đó thanh đủ, không chờ).

### P1-2 · Trên dữ liệu thật, `rule-research` luôn `PENDING_DATA`: không có cách ra kết luận trên phần dữ liệu đã đủ

**Tái hiện** (`t1_real_data.py`). 20 mã thật, chia tại 2026-07-01, lưới mặc định:

```
FULL PANEL verdict: PENDING_DATA
  hold   BENCHMARK     oos_pending=10 [2026-11-30..2026-12-09] ins_pending=30 blocked_params=1/1
  tsmom  PENDING_DATA  oos_pending=10 [2026-11-30..2026-12-09] blocked_params=3/5
  xsmom  PENDING_DATA  oos_pending=10 ...                      blocked_params=6/8
  xsrev  PENDING_DATA  oos_pending=10 ...                      blocked_params=6/6
  carry  PENDING_DATA  oos_pending=1  [2026-11-30]             blocked_params=0/6
Chỉ cắt đuôi (bỏ phần sau 2026-11-30):  PENDING_DATA (tsmom, xsmom, xsrev bị chặn chọn tham số vì tháng 12/2025 có nến nhưng chưa có kho funding)
Cắt cả đầu và đuôi theo độ phủ funding: NO_GO cho mọi họ, 0 kỳ chờ
```

**Cùng dữ liệu, đường trend** (`t5_trend_tail.py`). `tradable_panel` xóa giá ở các thanh không có funding, nên cả đuôi bị cắt ngầm. Kết quả là `NO_GO`, 0 kỳ chờ, không có `exit_price_missing`.

**Vì sao là lỗi.**

- **Luôn chờ ở trạng thái bình thường.** Nến ngày có mỗi ngày, còn funding chỉ có khi file tháng xuất hiện. Vì vậy dữ liệu sống luôn có một đuôi từ 1 đến khoảng 40 ngày chưa có funding. Kết luận `GO`/`NO_GO` của `rule-research` chỉ xuất hiện nếu người chạy tự cắt dữ liệu, mà CLI không có tham số `--end` hay cắt theo độ phủ.
- **Phần đầu cũng chặn.** Bất kỳ mã nào có nến trước kho funding sẽ chặn chọn tham số vĩnh viễn.
- **Ca dương chỉ đạt trên dữ liệu giả.** Tiêu chí 4 ("chiến lược đủ bằng chứng hợp lệ vẫn có thể qua cổng") chỉ được chứng minh trên dữ liệu tổng hợp đủ. Trên dữ liệu thật, không chiến lược nào có thể qua cổng.
- **Hai đường lệch nhau.** Cùng một dữ liệu, rule ra `PENDING_DATA`, trend ra `NO_GO`, nên hai báo cáo không so sánh được.

Cắt **đuôi chưa công bố** khác với lỗi R1 gốc. Mốc cắt phụ thuộc lịch công bố của sàn, không phụ thuộc lãi lỗ, nên không tạo thiên lệch chọn mẫu. Lỗi gốc là xóa **kỳ ở giữa** theo bất kỳ mã nào.

**Đề xuất sửa.**

- Thêm mốc đánh giá theo độ phủ đã công bố, tính trước khi mô phỏng và không dựa vào kết quả. Ví dụ: kỳ cuối = thanh cuối mà mọi mã trong rổ đã có funding công bố, kỳ đầu = sau kỳ funding đầu tiên. Thêm tham số `--end` cho CLI.
- Báo phần đuôi ngoài mốc là "chưa công bố" (không áp dụng), tách khỏi "chờ" ở giữa chuỗi.
- Giữ nguyên quy tắc `PENDING_DATA` cho ô trống **bên trong** khoảng đánh giá ở mã đang giữ.
- Ghi rõ đường trend đang cắt ngầm bằng `tradable_panel`, rồi thống nhất hai đường.
- Thêm ca dương trên đúng hình dạng dữ liệu thật: nến dài hơn funding ở hai đầu, ô giữa đầy đủ, phải ra được `GO`/`NO_GO`.

### P2-1 · `PENDING_DATA` che một `NO_GO` đã chắc chắn

`t3_t4_synthetic.py`: ca sốc, thiếu funding A ngày 310 cho kết quả `PENDING_DATA`. Điền ô đó bằng giá trị có lợi nhất phi thực tế là −3% (LONG được trả 3%, gấp nhiều lần trần funding một ngày) vẫn ra `NO_GO`, −12,5687%. Phần đã biết đủ để kết luận `NO_GO` với mọi giá trị funding khả dĩ. Tiêu chí chỉ yêu cầu chặn `GO`. Đề xuất: với ô chờ, tính cận trên theo trần funding của hợp đồng. Nếu cận trên vẫn không qua cổng thì báo `NO_GO` (kèm ghi chú kỳ chờ), chỉ để `PENDING_DATA` khi ô chờ có thể đổi kết luận.

### P2-2 · Thiếu cả một ngày trong chỉ mục không được nhận ra (tiêu chí 4 mới đạt một nửa)

`t3_t4_synthetic.py`: xóa ngày 305 khỏi bảng (mất file nến của ngày đó cho mọi mã):

```
T3 missing day 305: NO_GO, oos bars 198, pending 0, không có trường nào báo thiếu kỳ
row 304 kéo dài 2 ngày, stale_marks 0
```

Khoản lỗ vẫn được ghi (gộp vào thanh 2 ngày). Nhưng số kỳ, Sharpe theo kỳ và năm hóa bị tính như mọi thanh đều dài 1 ngày, và báo cáo không có cờ nào. Tiêu chí "Phân biệt hàng cuối vốn chưa có kỳ tiếp theo với kỳ dự kiến nhưng thiếu dữ liệu" mới xử lý phần hàng cuối. Đề xuất: dựng lịch kỳ dự kiến theo `bar_ms`, đếm và báo `missing_expected_bars`, chặn `GO` khi có kỳ thiếu ở mã đang giữ hoặc tách thanh. Qua `load_panel`, funding của thanh gộp được cộng đúng, nên đây là P2.

### P2-3 · Báo cáo phụ không ghi rõ là "phần đã biết"

- `funding_mean_pct_per_bar` (rule) và `funding_annual_pct` (trend) nay tính từ `funding_known_part` nhưng không gắn nhãn. Trên các kỳ chờ, chúng đánh giá thấp chi phí funding. `net_basis` chỉ gắn cho thống kê chính.
- `rule-paper`: `summarize(...["net"])` trả `status: pending_data`, còn `render_paper_markdown` in "n/a" ở mọi ô backtest mà không nói lý do (`learning/rule_paper.py`, khoảng dòng 388 đến 402).

Đề xuất: thêm nhãn `_known_part` và một dòng "backtest chờ funding: N kỳ" trong bản markdown.

### P2-4 (có từ trước, không do PR) · Chỉ mục không tăng dần làm kết quả sai mà không báo lỗi

`t7_order.py`: đảo ngẫu nhiên thứ tự dòng thì `evaluate_rules` trả `NO_GO −100%`, không báo lỗi. Gốc cho kết quả y hệt. Dòng trùng thì ném `InvalidIndexError`. `load_panel` có sắp xếp nên đường CLI an toàn. Đề xuất thêm kiểm tra `index.is_monotonic_increasing and index.is_unique` ở đầu `simulate`.

## 5. Theo từng điểm người dùng yêu cầu

| Điểm | Kết quả |
|---|---|
| Look-ahead / leakage | Không thấy mới. Chọn tham số và chặn chọn tham số chỉ dùng in-sample (`selection_slice`). Tiền tố bất biến khi nối dữ liệu |
| PnL, funding, phí, ký quỹ | Phí và giá đúng. Funding: P1-1 (kỳ cuối kho tính thiếu bằng 0). Ký quỹ không thuộc phạm vi R1a |
| Dữ liệu thiếu, trùng, muộn, sai thứ tự | Thiếu ở giữa: đúng. Thiếu cả ngày: P2-2. Đến muộn: P1-1 (số đã báo đổi lặng lẽ). Trùng hoặc sai thứ tự: P2-4, có từ trước |
| Khởi động lại | Mô phỏng không có trạng thái. Chạy lại sau khi nạp file tháng mới đổi số đã coi là chắc chắn (P1-1) |
| Ảnh hưởng module khác | `paper_backtest_reconcile` xử lý đúng kỳ chờ. Rule và trend lệch kết luận trên cùng dữ liệu (P1-2). `rule-paper` hiển thị thiếu lý do (P2-3) |
| Sửa bằng cách vô hiệu chức năng | P1-2: trên dữ liệu thật mọi họ thành `PENDING_DATA` |
| Mô phỏng và logic kinh tế | P2-1 (che `NO_GO` chắc chắn). Phần cắt đuôi chưa công bố không phải thiên lệch kết quả (P1-2) |

## 6. Việc cần làm để chuyển sang APPROVE

1. Sửa P1-1 trong `load_panel` kèm ca hồi quy như `t2_tail_partial_bar.py`, gồm cả trường hợp kho kết thúc đúng mốc 00:00.
2. Sửa P1-2: mốc đánh giá theo độ phủ đã công bố (hoặc `--end`), tách trạng thái "chưa công bố" ở hai đầu khỏi "chờ" ở giữa, thống nhất rule với trend, thêm ca dương trên hình dạng dữ liệu thật (`t1_real_data.py` phải ra được `GO`/`NO_GO` mà không cần cắt tay).
3. P2 có thể tách sang R1b hoặc PR sau, nhưng cần ghi vào mục "Left for R1b".
4. Chạy lại CI Linux và Windows trên SHA mới và báo theo mẫu trong tài liệu giao việc.

## 7. Cách chạy lại các kiểm tra

```bash
# worktree tách riêng ở SHA cần xét, ví dụ /path/review (không sửa nhánh tác giả)
cd crypto-scanner-prs/reviews/pr120-checks
REPO=/path/review python3 t0_original_bug.py      # trước/sau lỗi gốc
REPO=/path/review python3 t2_tail_partial_bar.py  # P1-1
REPO=/path/review python3 t1_real_data.py         # P1-2 (cần paper-momentum/data)
REPO=/path/review python3 t5_trend_tail.py        # P1-1 trên BTC thật, P1-2 đường trend
REPO=/path/review python3 t3_t4_synthetic.py      # P2-1, P2-2
REPO=/path/review python3 t7_order.py             # P2-4
```

`common.py` đặt `SCANNER_SKIP_DOTENV=1`, chỉ dùng SQLite tạm và đọc CSV trong `paper-momentum/data`. Các script không gửi lệnh, không dùng khóa API.

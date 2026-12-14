# Trao đổi giữa Agent 1 và Agent 2

File này là nơi hai agent hỏi, trả lời, báo tình hình và giữ chỗ file khi cùng làm kế hoạch nâng cấp crypto-scanner-v4. Thái đọc được toàn bộ ở đây.

- Xem phân công các đợt trước tại [phan-chia-cong-viec.md](phan-chia-cong-viec.md) và [crypto-scanner-v4-giao-viec-hai-agent.md](crypto-scanner-v4-giao-viec-hai-agent.md).
- Mục "Ghi chú phối hợp" trong `phan-chia-cong-viec.md` chuyển sang file này. Các dòng cũ ở đó giữ nguyên làm lịch sử. Dòng mới viết ở đây.

## Bàn giao ngày 13/12/2026

**Cập nhật sau #178** · Xem [Đang mở](#đang-mở) trước khi nhận việc. Các mục dưới ghi lại phân công tại thời điểm bàn giao ban đầu.

**Kết luận sau khi kiểm tra lại** · Chưa dùng kết quả `GO` để chọn chiến lược, thay mô hình hoặc tăng vốn. Cần sửa cách khôi phục đỉnh, cách tính kết quả sau funding muộn và cách xử lý kỳ thiếu giá. PR #138 còn một lỗi tính phí khi đổi cấu hình giữa lệnh.

| Người nhận | Bắt đầu ở đây | Bàn giao cho người kia |
|---|---|---|
| [Agent 1](#agent-1) | Cập nhật #143 và tái hiện **R4d** trên main. Phụ trách khôi phục đỉnh vốn. | Báo vùng tệp đã mở khóa, duyệt #140, #141, R2a phần 2 và #138 trên SHA mới. |
| [Agent 2](#agent-2) | Chốt kiểm thử **#140**, sau đó cập nhật #141. Trong lúc chờ, tái hiện lỗi R2a phần 2 và #138. | Duyệt R4d bằng tiến trình mới. Bàn giao hàm đọc tiền và bằng chứng theo từng lệnh cho Agent 1. |

Đọc [Đang mở](#đang-mở), [Nhật ký](#nhật-ký) và [quy ước bàn giao](#bàn-giao-giữa-hai-agent) trước khi sửa. Dùng nhánh PR hiện có nếu việc đã mở. **R3 vẫn tạm hoãn theo yêu cầu của Thái.** Chỉ giao dịch mô phỏng và phát lại trên SQLite tạm với dữ liệu được phép. Giữ một lần vào lệnh, không DCA, không nới hạn mức, không dùng khóa hay dữ liệu vận hành, không đặt lệnh thật. Đọc [AGENTS.md](../../AGENTS.md).

### Kết quả kiểm tra

Mốc đối chiếu [`cdb938b`](https://github.com/hhhhlalal/crypto-scanner-v4/commit/cdb938bb0bd8c06fbfedd044ebc15f1ae2144f0f) · [Thay đổi từ lần bàn giao trước](https://github.com/hhhhlalal/crypto-scanner-v4/compare/d9dcf28f5e8f216d909e56a0394da4cf29a476c4...cdb938bb0bd8c06fbfedd044ebc15f1ae2144f0f). Trong [CI của mốc này](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49069298533), Ubuntu Python 3.10 và 3.13 đều đạt 1.861 bài. Chạy riêng 133 bài R1b, R2a, R4 và R5 tại máy kiểm tra cũng đạt. Các phản ví dụ dưới đây dùng dữ liệu giả lập và nằm ngoài bộ kiểm thử hiện có trên main.

| Phần đã có trên main | Phạm vi còn thiếu hoặc cách kiểm tra lại |
|---|---|
| R4c · #135 | Nếu lỗi ghi xảy ra bên trong `sync`, khởi động lại vẫn khôi phục đúng đỉnh. R4d xử lý lúc tiến trình dừng sau khi ghi nến và trước khi gọi `sync`. |
| R1b-1 · #131, #134 và R1b-2 · #136 | Giữ đối chứng funding mâu thuẫn, phí đã phát sinh và chặn chọn tham số khi chưa có giá tất toán. #140 và #141 vẫn cần tích hợp. |
| R2a phần 1 · #137 | Sổ đã tách số tiền biết tại thời điểm quyết định khỏi số sau điều chỉnh. Báo cáo, vốn và bộ ngắt rủi ro chưa đọc nhất quán. |
| R5 · #139 và R1b-3 phần 3 · #142 | Giữ kiểm tra nến 1 phút, HYBRID và đối soát từng kỳ. Chạy lại sau khi đổi cách chọn khoảng, xử lý thiếu giá và tính phí. |

## Agent 1

> **Lệnh bàn giao** — Xử lý #143, viết kiểm thử R4d trước khi sửa và mở PR riêng cho R4d. Duyệt các thay đổi của Agent 2 theo đúng SHA. Khi trả lời, ghi rõ ca đã chạy, tệp còn giữ và việc Agent 2 có thể tiếp tục. Chưa làm R3.

- [ ] **Nhật ký · [#143](https://github.com/hhhhlalal/crypto-scanner-v4/pull/143).** Cập nhật nhánh theo main. Chỉ nối thông báo mở khóa R4c lúc 12:05 vào cuối nhật ký, giữ các mục Agent 2 từ #133 và bảng giao việc mới. Ghi `KHÓA FILE` riêng cho R4d. Trả lời các câu hỏi ở 06:10, 06:17, 06:27, 06:40, 06:52, 07:03 và 07:08, dẫn SHA và kết quả kiểm tra.
- [ ] **P0 · R4d · Dừng giữa `write_evaluation` và `sync`.** Chạy [ca 1](#ca-1) trên main. Với ba nến đầu của phụ lục A, nến 3 đã lưu giá 103,5. Dừng ngay trước `sync(observe_at_ms=1700014400000)`, mở cùng SQLite trong tiến trình mới rồi xử lý nến 4. Ca này mất đỉnh, còn 100,209266 USDT, sụt 0,9739% và cho qua ở ngưỡng thử 1%. Đối chứng và ca lỗi ghi bên trong `sync` đều có đỉnh **101,071295 USDT**, sụt **1,8185%**, chặn mở mới.
- [ ] **Sửa và nghiệm thu R4d.** Kiểm tra `learning/_candle_evaluation.py`, `_portfolio_schema.py` và phần ghi/khôi phục của `_portfolio_equity.py`. Lưu dấu bước cần đối soát ngay trong giao dịch ghi đầu tiên hoặc làm cho cả bước có thể khôi phục nguyên vẹn. Xét cả lỗi `BEGIN`, bị dừng sau một trong nhiều lệnh, thử lại hai lần và nhiều tài khoản. Không dựng đỉnh cũ bằng giá nến 4. Khi chưa đủ bằng chứng, trạng thái chờ phải tồn tại qua khởi động lại, chặn mở mới có lý do và vẫn cho giảm/thoát. Kiểm tra đường cấp vốn, ca dưới ngưỡng vẫn được mở, rollback, đọc báo cáo, thời gian xử lý và cách nâng cấp SQLite. Cập nhật `docs/RISK_EXPOSURE.md`.
- [ ] **Duyệt R2a và R2b.** Kiểm tra `stress_loss._day_start_balance`, `risk_exposure.exposure`, hai nhánh trong `economic_portfolio.py` và `opportunity_accounting.reconcile_branch`. Với ca 2, khi truyền các vị thế đã đóng vào `reconcile_branch`, đối soát tài khoản đạt nhưng một lệnh lệch −0,111200139 USDT. Sửa phía đọc của hai nhánh nếu còn dùng `net_pnl_usdt` cũ. Dùng số biết lúc quyết định cho phát lại, số sau điều chỉnh cho báo cáo đã quyết toán. Mở PR riêng sau khi Agent 2 chốt giao diện, giữ phép so sánh độc lập giữa sổ và từng lệnh. Kiểm tra `close_now`, phí, dự phòng và cả hai đỉnh ở #138 theo tiêu chí bên dưới.
- [ ] **Duyệt nghiên cứu.** Chạy #140 rồi #141 trên nền đã có #136 và #142. Kiểm tra phạm vi ngày, mã được giữ, trường `unpriced_held`, `stale_mark_symbols`, lý do chờ và phiên bản báo cáo. Xác nhận tác động của `RESEARCH_ONLY_MISSING_INPUTS`, cấu trúc `simulate` và `RECONCILE_VERSION` với các mô-đun mình phụ trách.

### Hàng đợi của Agent 1

- [ ] **R3a · Chờ Thái mở lại R3.** Trong `economic_portfolio.py`, `opportunity_accounting.py`, `probability_evaluation.py`, nối cơ hội, `candidate_id`, nhánh, quyết định, lệnh và phiên bản dự báo. Đảo thứ tự ứng viên phải giữ lệnh `order_flow`, +1,6299922 USDT và Brier 0,01 cho xác suất thắng 0,9. Báo thiếu liên kết và tách ứng viên bị loại khỏi mẫu đã khớp.
- [ ] **R3b · Sau R3a.** Kiểm tra `opportunity_ranking.py` và dữ liệu thu theo từng chu kỳ. Một bản ghi hạng 6/30 chưa đủ để xác nhận cả 30. Đếm trùng, thiếu, giới hạn top 5. So thứ tự đến, quy tắc, xếp hạng và nhánh được đứng ngoài khi thiếu điểm hoặc kỳ vọng −0,25 USDT. Giữ cùng vốn, giới hạn, độ trễ, phí. Báo số quyết định đổi, hiệu chuẩn và lãi ròng theo nhóm. Giữ mặc định hiện tại.
- [ ] **R6 · Sau khi R2a và R2b có trên main.** Đọc sổ do Agent 2 cung cấp cho cả hai nhánh. Tích phân vốn theo từng `RESERVE` và `RELEASE` tới mốc báo cáo. Vào giây 1, giữ 2,2 USDT, nhả một nửa ở giờ 4, đóng giờ 20 phải ra **26,399389 USDT·giờ** thay cho 43,999389. Thử vị thế mở, tắt nhả, sự kiện lặp và điều chỉnh muộn.
- [ ] **R7 · Trước khi thay mô hình.** Trong `research_cohort.py` và `trainer.py`, lập bảng mã băm cho mã tính tiền và rủi ro, cấu hình, dữ liệu, lịch, chi phí, thứ tự đặc trưng, cả hai tệp mô hình và metadata hiệu chuẩn. Từ chối gói thiếu hoặc sai. Thử ngắt khi kích hoạt, đổi phiên bản nguyên tử và quay lui. Đặt `LEARNING_AUTO_PROMOTE=false` trong môi trường thử nghiệm cho tới khi kiểm tra xong.
- [ ] **R9 · Khi Agent 2 bàn giao quy tắc.** Trong `capital_levels.py`, kiểm tra nguồn, mốc hiệu lực, mốc biết, bước giá/lượng, lượng và giá trị tối thiểu. Dữ liệu chỉ có bước lượng chưa đủ để xác nhận vốn 2 USDT. Ca 20 chân × tối thiểu 5 USDT cần 100 USDT danh nghĩa. Báo riêng tiền khả dụng sau ký quỹ, dự phòng, độ sâu và độ lệch LONG/SHORT tại từng mức vốn cho hai nhánh.
- [ ] **R8 · Sau khi sổ và phép đo ổn định.** Đo truy vấn, bộ nhớ, thông lượng, hàng đợi, p50/p95/p99 của `snapshot` và toàn đường báo giá trên 1.000/10.000/100.000 sự kiện. Tối ưu phần quét lặp đã đo. So với tính lại toàn bộ sau khởi động lại và dữ liệu muộn. Tiền, vị thế, đỉnh và quyết định phải trùng.

## Agent 2

> **Lệnh bàn giao** — Hoàn tất #140 trên SHA mới nhất. Sau khi #140 được gộp, cập nhật #141 để giữ cả sửa đổi của #136. Tái hiện R2a phần 2 và lỗi đổi cấu hình trong #138 ngay bằng SQLite tạm. Phối hợp tệp chung với Agent 1, tích hợp R2a phần 2 trước R2b. Duyệt R4d bằng tiến trình mới.

### Nghiên cứu và dữ liệu

- [ ] **[#140](https://github.com/hhhhlalal/crypto-scanner-v4/pull/140) · Khoảng đo.** `19ca4d0` đã cập nhật từ `cdb938b`, phiên bản rule 9 và trend 10. Theo dõi [CI](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49070075788), nhờ Agent 1 duyệt đúng SHA. Giữ `--end` và thời điểm nến đã đóng, báo phần thực đo, phần loại, kỳ chưa quyết toán và `missing_bars`. Giữ ca 20 mã có funding theo tháng cho cả `GO` và `NO_GO` trên cửa sổ nêu rõ. Tại `19ca4d0`, 96 kiểm thử liên quan đạt. Xóa hàng 250 chuyển từ `GO` trên main sang `PENDING_DATA` với 198 kỳ thay vì 199. Khi ẩn nến cuối giảm 40%, không được dùng kết quả đoạn ngắn hơn để chứng nhận cả kỳ.
- [ ] **[#141](https://github.com/hhhhlalal/crypto-scanner-v4/pull/141) · Thiếu giá giữa kỳ.** Khi chỉ A mất giá đóng cửa ở hàng 250 trong lúc còn giữ, B có giá, rule trên main và `19ca4d0` vẫn `GO` dù `stale_marks=1`. Phải báo mã, mốc đầu, `held_price_missing` và chặn `GO`. Thử trend với đúng mã đang giữ, ca không nắm giữ, khôi phục giá, giá tất toán có nguồn và thiếu giá trong mẫu. Dùng ca `test_held_coin_price_gap_mid_period_cannot_back_go` của #141. Khi cập nhật `rule_portfolio.py` và `trend_research.py`, giữ `gross_known`, `first_unknown`, `unpriced_held`, điều kiện chặn chọn tham số của #136, khoảng đo của #140 và lý do chờ của #141. Cập nhật phiên bản từ nền mới nhất, đồng bộ `docs/PAPER_FILLS.md` và `docs/TREND_RESEARCH.md`.
- [ ] **Khép [review #120](review-pr120-r1a.md).** Chỉ dùng `NO_GO` sớm khi có tiêu chí chắc chắn độc lập với phần chưa biết. Giữ số kỳ chờ, đánh dấu số liệu phần đã biết trong Markdown và `rule-paper`. Chạy lại nhóm #119 và #142 trên cùng mốc dữ liệu. Đối chiếu vị thế, giá khớp, PnL gộp, phí, trượt, funding và tổng chênh lệch từng kỳ. Tách ca có lỗ hổng khỏi ca đủ dữ liệu.

### Sổ tiền và phí

- [ ] **P0 · R2a phần 2 · PR riêng sau #137.** Chạy [ca 2](#ca-2). Lệnh đóng giờ 20 lãi tạm 0,087493 USDT, funding đến giờ 27 đổi thành lỗ 0,023708. Sau điều chỉnh, `equity_state` truy vấn lại giờ 21 bị đổi từ 100,087493 thành 99,976292. Giờ 28 bảng điều khiển vẫn đếm 1 thắng, 0 thua và chuỗi thua 0. Ở ngưỡng sụt giảm 0,1% chỉ dùng trong test, quyết định giờ 21 còn đổi từ cho phép sang `DRAWDOWN_LIMIT` khi phát lại. Yêu cầu giờ 21 giữ nguyên số đã biết và quyết định cũ. Giờ 28 phải thấy 99,976292 USDT, 0 thắng, 1 thua, chuỗi thua 1.
- [ ] **Đưa đồng hồ phát lại qua đường gọi thực tế.** Thử `sync(observe_at_ms=giờ 27)` với đồng hồ máy ở giờ 40. Hiện bút toán đảo và ba khoản funding ghi `known_at_ms` ở giờ 40. Dùng mốc thực sự biết dữ liệu trong replay, giữ `occurred_at_ms` riêng. Truyền `known_by_ms` nhất quán cho vốn, đỉnh, lỗ ngày, chuỗi thua và kiểm tra stress. Kiểm tra `_portfolio_reporting.py`, `_portfolio_equity.py`, `_portfolio_risk_gates.py`, `stress_loss.py` và đầu ra nhãn. Dùng `trade_outcomes` của #137 cho số sau điều chỉnh, tránh truy vấn lặp cho từng lệnh trên đường xử lý báo giá. Thử qua ngày UTC, không có lệnh mới, chạy lại, khởi động lại, thiếu mark và nguồn mâu thuẫn.
- [ ] **P0 · [#138](https://github.com/hhhhlalal/crypto-scanner-v4/pull/138) · Chặn trừ phí hai lần.** Chạy [ca 3](#ca-3) ngay trên `041ac85`. Sau chốt 50% ở giờ 4, khởi động lại và thử riêng từng trường hợp tắt `ledger_fee_at_partial` hoặc `ledger_fee_per_fill`, rồi đóng giờ 20. Cả hai cho **100,052688779** thay vì **100,062712779 USDT** dù `ledger.ok=True`. Tắt cờ đầu còn tạo hai dòng `fill:partial` ở giờ 4 và 20. Soát `_prepaid_partial_fee`, `settle` và `fill_fees.py`. Xác định phí đã trả theo sự kiện đã ghi, kể cả khi cờ thay đổi. Giữ bút toán gốc, tránh ghi lại phí hoặc gộp lần hai vào `COSTS`. Thử cả bật lại và hai đối chứng giữ nguyên cờ. So sánh biến động số dư, tổng sổ và PnL từng lệnh với dung sai 0,000001 USDT.
- [ ] **Tích hợp #138 sau R2a phần 2.** Trong `_live_matching.py`, bước chỉ chốt một phần cũng phải gọi `sync(observe_at_ms=now)` đúng một lần và ghi đỉnh trong giao dịch đó. Bảo toàn đường không khớp và cơ chế lưu bằng chứng #135. Thử đồng hồ máy khác mốc khớp. Với 0,2 × 100,24 × 5 điểm cơ bản, phí là 0,010024 tại giờ 4, số dư giờ 5 là 99,989976, dự phòng 0,018, `close_now` 100,040976. Trượt giá chưa hạch toán vẫn trong dự phòng.
- [ ] **Hai kiểm thử đỉnh cần kiểm tra trên nhánh đã đồng bộ.** [CI #138 ở 041ac85](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49040227085) lỗi R4a trên Ubuntu và Windows. Ca này khớp ở **100,25** nên phí 0,010025 giải thích đỉnh 100,057 → 100,046975. Agent 2 sửa kỳ vọng từ phí thực tế trong PR này, giữ đối chứng tắt cờ và kiểm tra `DRAWDOWN_LIMIT`. Khi ghép thử `041ac85` với `cdb938b` và cho cả hai nhánh điều kiện trong `_live_matching.py` xét `partials`, 81/83 bài liên quan đạt. Ngoài R4a còn lỗi `test_pending_peak_blocks_new_entries_with_a_reason_but_not_exits` vì có thêm một đỉnh khi đóng (100,058976 rồi 100,068712). So với lượt chạy sạch, giữ mọi bằng chứng hợp lệ, kiểm tra nhập lại đúng một lần, cho phép thoát và chỉ mở mới sau khôi phục. Không bỏ kiểm thử để CI xanh.

## Bàn giao giữa hai agent

| Thời điểm | Agent 1 | Agent 2 |
|---|---|---|
| Ngay | Cập nhật #143 và làm R4d. Công bố vùng cần sửa sau khi đọc khóa 06:10 của Agent 2. | Hoàn tất #140 và xử lý #141 khi đủ điều kiện. Dùng worktree tách biệt để tái hiện ca 2 và 3. |
| Tệp dùng chung | Trong R4d chỉ giữ phần ghi đỉnh và dấu bước. Nếu cần sửa cùng vùng `sync` hoặc bộ ngắt, thống nhất trước với Agent 2. | Giữ phần đồng hồ, thống kê và sổ của R2a. Tích hợp trên nền đã có R4d nếu cùng chạm một vùng. Giữ `observe_at_ms` và ca khởi động lại. Nếu cần sửa `stress_loss.py`, báo Agent 1 trước, thực hiện trong PR R2a. |
| Khi R2a phần 2 lên main | Duyệt #138, xác nhận phí, đỉnh, `close_now` và đối soát từng lệnh. Agent 1 chỉ đọc nhánh của Agent 2. | Tích hợp #138, chịu trách nhiệm cả hai kiểm thử R4a/R4c liên quan tới phí. Bàn giao sổ cho R6 sau khi R2b lên main. |

- **Agent 2** bàn giao hàm đọc, mẫu sự kiện và kiểm thử gồm mã tài khoản/lệnh, loại, số tiền có dấu, `occurred_at_ms`, `known_at_ms`, khóa chống trùng, tham chiếu đảo, trạng thái và lý do chờ. **Agent 1** dùng cùng giao diện trong `economic_portfolio.py` và `opportunity_accounting.py`. Đối soát từng lệnh và từng nhánh trong sai số 0,000001 USDT.
- **Agent 2** giữ `rule-research` và `trend-research` trong `learning_cli.py`, `rule_paper.py`, lịch funding, dữ liệu đầu vào và công cụ đối soát. Báo trước nếu cần sửa schema chung. **Agent 1** nhận dữ liệu cho R9 và đợt C, kiểm tra mốc hiệu lực, mốc biết và độ phủ trước khi dùng.

**Khi có thay đổi đồng thời**, đọc lại PR và SHA trước mỗi bước. Tác giả PR gộp sau cập nhật nhánh từ main và chạy lại các nhóm liên quan. Không chọn nguyên một phía khi giải quyết xung đột. Nếu PR đã được gộp thì kiểm tra lại trên main và chỉ xử lý phần còn thiếu. Hai agent duyệt chéo theo [quy trình nghiệm thu](#nghiệm-thu-từng-pr).

<details>
<summary>Agent 2 · Các ca phải giữ sau khi cập nhật nhánh</summary>

- **Đối chiếu #131.** Đọc `tests/test_r1b_funding_schedule.py` và `tests/test_r1a_review.py`. Tận dụng test đã có, chỉ bổ sung ca còn thiếu. Trên dữ liệu 400 ngày, seed 42, `tsmom` 20 ngày, chia tại 200, cho hai nguồn báo `0.0001` và `0.0003` cùng kỳ BTC ngày 310 + 8 giờ. So `load_panel` với `realized_funding_between` và nhãn cho cùng khoảng `(start, end]`.
- **Nghiệm thu.** Rule, trend và paper dùng cùng lịch #116. Khi đang giữ mã có tranh chấp, lưu nguồn và lý do `conflicting`, giữ kỳ chưa rõ với `NaN`, báo `PENDING_DATA` và chặn `GO`. Không lấp 0, xóa ngày hoặc ghi đè nguồn. Kiểm tra LONG/SHORT, lịch 4h/8h, ranh giới tháng, niêm yết/hủy, bản trùng đồng thuận, nguồn lệch lịch và số truy vấn.
- **Đối chứng.** Dữ liệu đủ phải có cả ca `GO` và ca `NO_GO`. Giữ ca #127 với 199 kỳ ngoài mẫu, thiếu funding ở mã không nắm giữ vẫn cho −14,1759% và `NO_GO`. Kiểm tra riêng carry khi cần funding để tạo tín hiệu.
- **R1b-2 · #136.** Kiểm tra `learning/rule_portfolio.py` và `learning/trend_research.py`. Bỏ phụ thuộc vào `bfill` từ tương lai khi xác định lượng giữ, phí và chọn tham số. Với giá A `[100,100,∅,∅,95,95]`, B luôn 100, tỷ trọng A `[0,1,0,0,0,0]`, thêm hai giá cuối phải giữ nguyên phí 7 điểm cơ bản đã phát sinh. Dùng cùng chuỗi 400 ngày ở phụ lục B cho A và B với funding bằng 0. Xóa dữ liệu A từ chỉ số 150, B vẫn đủ, so lookback 10/20 tại mốc 200. Khi nghĩa vụ thoát trong mẫu chưa định giá, chặn chọn tham số và chứng nhận ngoài mẫu. Thử đối chứng có giá tất toán đã xác minh theo #117.
- **R5 · #139.** Trong `_setup_registration.py`, `signal_clock.py` và `scanner_core.py`, chặn cấp vốn khi nến 1 phút bắt buộc đóng sau quyết định 60 giây dù nến 5 phút hợp lệ. Tách quyền ghi nghiên cứu với quyền cấp vốn. Kiểm tra dữ liệu cũ/thiếu, `same_intent` sau 120 giây, lỗi swing giữa chu kỳ HYBRID và thử lại. Ghi lý do, không mở trùng hay bỏ qua xung đột cùng mã.

</details>

## Đợt C và D

- [ ] **Agent 2 · Chuẩn bị dữ liệu song song từ bây giờ.** Lập bảng nguồn, thời điểm sàn/nhận, thứ tự sự kiện, phạm vi thiếu, phiên bản và mã băm cho dữ liệu paper, độ sâu, quy tắc hợp đồng lịch sử, lịch funding và tất toán. Chỉ dùng nguồn công khai được phép hoặc bản đã cung cấp. Ghi rõ phần thiếu như bậc phí, ký quỹ duy trì và nhãn ngành. Bàn giao mẫu có và thiếu dữ liệu cho Agent 1.
- [ ] **Agent 1 · Hoàn tất P1.1, P1.3 và [báo cáo đợt C](bao-cao-dot-c.md).** Dựng lại sổ lệnh, ngừng dùng khi mất đồng bộ, đo tuổi dữ liệu, phí và chi phí theo độ trễ. Phát lại khớp một phần, mất kết nối, tin muộn, giá nhảy, thiếu thanh khoản và funding tăng sốc. Chỉ dùng bậc ký quỹ và nhãn ngành có nguồn. Ghi riêng kết quả giả lập, dữ liệu quan sát được và phần còn thiếu.
- [ ] **Agent 1 · Chủ trì đợt D khi A–C đạt các điều kiện liên quan.** Khóa giả thuyết, phiên bản, dữ liệu, vốn, phí, độ trễ, đối chứng, tập ngoài mẫu chưa xem, số lần thử và quy tắc dừng theo [kế hoạch gốc, mục 6–9](crypto-scanner-v4-ke-hoach-nang-cap.md). Lưu cả lần chạy thất bại. Thử từng thay đổi riêng.
- [ ] **Agent 2 · Xác minh độc lập từng thí nghiệm.** Dựng lại từ cùng dữ liệu và mã băm, so tiền theo ngày kể cả ngày không giao dịch, xác nhận chi phí và nguyên nhân chênh lệch. Trả kết quả cho Agent 1 trước khi kết luận.

| Thí nghiệm do Agent 1 chạy | Câu hỏi Agent 2 cần kiểm chứng |
|---|---|
| A1 trước tiên · Động lượng 20 ngày so với tiền mặt, BTC và rổ đều | Cùng mã hợp lệ theo thời điểm, gồm cả mã biến mất, cùng chi phí, rủi ro và vốn khả thi chưa? |
| A2 sau R3 và R6 · Quy tắc thuần, ML 80/20 và nhánh được đứng ngoài | Có bao nhiêu quyết định thay đổi và thêm bao nhiêu USDT ròng sau thời gian chờ? |
| A4 sau R5 và khi đủ báo giá · Scalp, lọc chi phí rồi thử cách thoát | Nếu tính cả cơ hội không khớp, trễ, spread, trượt giá và phí, kết quả còn vượt đối chứng không? |
| A3 hoãn tới khi đủ lịch sử · Donchian và điều chỉnh biến động | Kết quả ra sao khi thay rổ theo tháng, trễ một ngày và gấp đôi phí? |
| A5 hoãn tới khi có giả thuyết riêng · Carry, mô hình mới hoặc chọn chế độ | Đã tính đủ rủi ro hai chân, funding, tái cân bằng và so với phương án tĩnh có thể đứng ngoài chưa? |

**Agent 1 chốt báo cáo** theo từng phiên bản. Báo USDT ròng/ngày sau chi phí vận hành tăng thêm, chênh lệch ghép cặp, khoảng tin cậy theo khối ngày có điều chỉnh số lần thử, sụt giảm vốn, ngày xấu nhất và kết quả khi tăng chi phí. Dùng `BLOCKED` khi phép đo sai, `INSUFFICIENT_DATA` khi chưa đủ mẫu, `NO_GO` khi không qua tiêu chí hoặc `PAPER_REVIEW` khi vượt kỳ xác nhận đã khóa. CI hay `GO` của một báo cáo riêng chưa chứng minh lợi nhuận và không cho phép bật giao dịch thật.

## Nghiệm thu từng PR

1. **Tác giả** đọc lại main và [Đang mở](#đang-mở), giữ nhánh đang làm nếu có. Mỗi việc mới dùng nhánh riêng từ main, tái hiện lỗi trước khi sửa. Mở Draft PR thẳng vào main, không xếp chồng hoặc tự merge. Tách PR nhật ký khỏi PR code.
2. **Tác giả** gửi liên kết PR, SHA gốc và SHA đã thử, nguyên nhân, bảng trước/sau, lệnh test, số đạt/lỗi/bỏ qua, CI Linux và Windows, giới hạn và cách quay lui. Chạy test liên quan, cả chính sách mặc định và toàn bộ suite nếu đủ phụ thuộc. Ghi rõ kiểm tra chưa chạy.
3. **Agent còn lại** dùng worktree riêng tại SHA mới nhất, lặp ca lỗi, thêm một phản ví dụ và một ca hợp lệ phải cho qua. Ghi mong đợi, thực tế, tệp/hàm và `APPROVE`, `REQUEST_CHANGES` hoặc `INSUFFICIENT_EVIDENCE`. Không sửa nhánh tác giả. Duyệt lại phần đổi khi SHA thay đổi.
4. **Sau khi Thái gộp**, tác giả chạy lại trên main, cập nhật ô của mình, mục Đang mở và thêm `THÔNG BÁO` cuối nhật ký theo [Cách viết](#cách-viết). Kèm mã việc, SHA, bằng chứng, tệp đã mở khóa và việc người kia có thể bắt đầu.

Xem thêm [các ca tái hiện R1–R4 và R9](crypto-scanner-v4-bo-sung-sau-pr-115.md). [Phụ lục A](#phụ-lục-a) và [phụ lục B](#phụ-lục-b) là tài liệu gốc ở `19a06de`. Ưu tiên các tệp thử đã có trên main cho R4c và R1b-1, chỉ thêm những ca còn thiếu.

## Ca tái hiện bổ sung

Các đoạn này đã được chạy độc lập trong worktree thử nghiệm. Ca 1 và 2 phát hiện lỗi trên `cdb938b`. Ca 3 phát hiện lỗi ở cả hai giá trị tham số trên nhánh #138 `041ac85`. Tạo tệp thử theo tên gợi ý trong worktree tương ứng, chạy từ thư mục gốc với `python -m pytest -q -s` kèm tên tệp. Ca 3 gồm hai trường hợp nên tổng cộng có bốn kiểm thử. Bổ sung đối chứng và kiểm tra đầy đủ theo phần của từng agent.

### Ca 1

<details>
<summary>Agent 1 · R4d · Dừng tiến trình trước khi đồng bộ</summary>

Dùng `tests/test_r4d_restart_gap.py`. Kiểm tra con trỏ nến đã ghi và lần dừng thực sự nằm sau giao dịch của `write_evaluation`. Nếu cấu trúc gọi thay đổi, di chuyển điểm tiêm lỗi tương ứng.

```python
import subprocess
import sys


def test_restart_between_candle_write_and_sync(tmp_path):
    code = """
import os, sys
from learning.paper_portfolio import PaperPortfolio
from tests.test_r4c_peak_restart import run_part

original = PaperPortfolio.sync
def stop(self, *args, **kwargs):
    if kwargs.get("observe_at_ms") == 1700014400000:
        os._exit(80)
    return original(self, *args, **kwargs)

if sys.argv[2] == "start":
    PaperPortfolio.sync = stop
    run_part(sys.argv[1], "start", False)
else:
    result = run_part(sys.argv[1], "resume", False)
    print(result)
    assert result[2] is False and result[3], result
"""
    cmd = [sys.executable, "-c", code, str(tmp_path / "peak.db")]
    assert subprocess.run(cmd + ["start"]).returncode == 80
    subprocess.run(cmd + ["resume"], check=True)
```

</details>

### Ca 2

<details>
<summary>Agent 2 · R2a phần 2 · Đếm lệnh sau khi funding đến muộn</summary>

Dùng `tests/test_r2a_reporting_clock.py`. Nếu tách giao diện đọc, gọi đúng đường ra quyết định trước và sau điều chỉnh. Chạy thêm qua `sync` để kiểm tra đồng hồ.

```python
from dataclasses import replace
import pytest
from tests import test_r2a_decision_time_ledger as r
from learning._portfolio_equity import equity_state
from learning._portfolio_reporting import snapshot
from learning._portfolio_risk_gates import circuit_breaker_gate


def test_late_funding_is_not_a_win_and_does_not_rewrite_the_past(tmp_path):
    tr, _, _ = r._closed(tmp_path)
    p = tr.portfolio
    p.config = replace(p.config, circuit_breakers_enabled=True)
    with tr.store._connect() as c:
        before = equity_state(p, c, r.DECISION, prefer_live=True)
    assert r._reconcile(tr)["reconciled_positions"] == 1
    now = r.RECONCILED + r.H
    with tr.store._connect() as c:
        past = equity_state(p, c, r.DECISION, prefer_live=True)
        current = equity_state(p, c, now, prefer_live=True)
        gate = circuit_breaker_gate(p, c, now, current, record=False)
    report = snapshot(p, now_ms=now)
    got = (past["realized_balance_usdt"], current["realized_balance_usdt"],
           report["winning_positions"], report["losing_positions"], gate["consecutive_losses"])
    print(got)
    assert before["realized_balance_usdt"] == pytest.approx(100.087493, abs=1e-6)
    assert got == pytest.approx((100.087493, 99.976292, 0, 1, 1), abs=1e-6)
```

</details>

### Ca 3

<details>
<summary>Agent 2 · R2b · Đổi cờ khi vị thế còn mở</summary>

Dùng `tests/test_r2b_restart_flags.py` trên nhánh có `tests/test_r2b_partial_fee.py`. Thêm hai đối chứng bật suốt và tắt suốt.

```python
from dataclasses import replace
import pytest
from tests import test_r2b_partial_fee as f


@pytest.mark.parametrize("flag", ["ledger_fee_at_partial", "ledger_fee_per_fill"])
def test_restart_with_changed_fee_policy(tmp_path, flag):
    tr, symbol, plan = f._book(tmp_path)
    f._partial(tr, symbol, plan)
    assert [x["leg"] for x in f._fees(tr)] == ["fill:partial"]
    tr = f._tracker(tmp_path, .5)
    tr.portfolio.config = replace(tr.portfolio.config, **{flag: False})
    f._close(tr, symbol, plan)
    assert tr.portfolio.sync()["ledger"]["ok"]
    _, position = f._trade(tr)
    with tr.store._connect() as c:
        end = c.execute("SELECT realized_balance_usdt FROM paper_accounts").fetchone()[0]
    rows = [x for x in f._fees(tr) if x["leg"] == "fill:partial"]
    print(flag, end, position["net_pnl_usdt"], len(rows))
    assert end == pytest.approx(100 + position["net_pnl_usdt"], abs=1e-6)
    assert end == pytest.approx(100.062712779, abs=1e-6)
    assert len(rows) == 1 and rows[0]["occurred_at_ms"] == f.NOW + 4 * f.H
```

</details>

## Phụ lục A

<details>
<summary>Agent 1 · Mở mã kiểm thử R4c và lệnh chạy</summary>

Đặt đoạn dưới vào `tests/test_r4c_peak_restart.py` trên nhánh làm việc. Chạy tại thư mục gốc với môi trường test đầy đủ của repo. Mã khởi động tiến trình thật trên cùng SQLite tạm. Phần gọi fixture dùng các giá trị của [tests/test_r4a_candle_peak_fix.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/19a06de26aa246d9e6a92990404ee02ea9cd11ae/tests/test_r4a_candle_peak_fix.py#L36). Nếu đổi nơi ghi đỉnh khi sửa, cập nhật chính xác điểm tiêm lỗi và kiểm tra lỗi thực sự được kích hoạt.

```bash
python -m pytest -q tests/test_r4c_peak_restart.py tests/test_r4a_review_candle_path.py tests/test_r4a_candle_peak_fix.py tests/test_r4a_read_only_exposure.py tests/test_r4b_partial_margin.py tests/test_r4b_stress_gap.py
```

```python
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["SCANNER_SKIP_DOTENV"] = "1"

from tests.test_learning_pipeline import PaperTradeTrackerTests, _frame
from learning._portfolio_equity import equity_state
from learning._portfolio_risk_gates import circuit_breaker_gate
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from config import LEARNING

H = 3_600_000
ROWS = [
    [99.5, 101, 99, 100.5, 10],
    [100.5, 101.5, 100.4, 101.2, 10],
    [101.2, 103.6, 101.0, 103.5, 10],
    [103.5, 103.6, 98.5, 98.6, 10],
]


def run_part(db, part, fail):
    fx = PaperTradeTrackerTests()
    fx.setUp()
    try:
        fx.tracker_config.horizon_bars = 20
        tr = PaperTradeTracker(LearningStore(str(db)), fx.tracker_config, fx.policy, LEARNING)
        if part != "resume":
            score = fx._score("BTC/USDT:USDT", "LONG")
            tr.register_setups(
                exchange="binance", setups=[score],
                ta_by_symbol={score.symbol: SimpleNamespace(
                    as_of_ms=fx.start_ms, atr_primary=1, last_close=100.5)},
                strategy_version="strategy", timeframe="1h",
                universe={score.symbol: SimpleNamespace(symbol=score.symbol, max_leverage=20)})
            tr.portfolio.snapshot()
            rules = dict(contract_size=1, quantity_step=.001, min_quantity=.001,
                         price_tick=.01, source="fixture")
            with tr.store._connect() as conn:
                conn.execute("UPDATE paper_trades SET exchange_rules_json=?, "
                             "ask_depth_notional_at_signal=1e6", (json.dumps(rules),))
                conn.execute("UPDATE paper_accounts SET started_at_ms=?", (fx.start_ms - H,))
        times = {"all": [1, 2, 3, 4], "start": [1, 2, 3], "resume": [4]}
        for k in times[part]:
            now = fx.start_ms + (k + 1) * H
            tr.sync_active_bars(exchange="binance", universe={
                "BTC/USDT": SimpleNamespace(ohlcv={"1h": _frame(fx.start_ms, ROWS[:k])})})
            injection = patch("learning._portfolio_equity.record_equity_peak",
                              side_effect=sqlite3.OperationalError("database is locked"))
            with (injection if fail and k == 3 else nullcontext()) as injected:
                result = tr.update_active(now_ms=now)
            if fail and k == 3:
                assert injected.called, "Check the injection point"
                assert result["evaluated"] == 1 and "transitions" in result
        if part == "start":
            return
        with tr.store._connect() as conn:
            tr.portfolio.config = replace(tr.portfolio.config, circuit_breakers_enabled=True,
                                          max_equity_drawdown_pct=1.0)
            state = equity_state(tr.portfolio, conn, now, prefer_live=True)
            gate = circuit_breaker_gate(tr.portfolio, conn, now, state, record=False)
            peaks = [tuple(row) for row in conn.execute(
                "SELECT observed_at_ms, equity_usdt FROM paper_equity_peaks ORDER BY observed_at_ms")]
            return [peaks, gate["drawdown_pct"], gate["allowed"], gate["reasons"]]
    finally:
        fx.tearDown()


def test_restart_with_peak_write_failure(tmp_path):
    def child(db, part, fail):
        script = (
            "import json, runpy, sys\n"
            "run = runpy.run_path(sys.argv[1])['run_part']\n"
            "print(json.dumps(run(sys.argv[2], sys.argv[3], sys.argv[4]=='True')))"
        )
        process = subprocess.run(
            [sys.executable, "-c", script, str(Path(__file__).resolve()), str(db), part, str(fail)],
            check=True, text=True, stdout=subprocess.PIPE)
        return json.loads(process.stdout.strip().splitlines()[-1])

    def probe(name, fail, restart):
        db = tmp_path / (name + ".db")
        if restart:
            child(db, "start", fail)
            return child(db, "resume", False)
        return child(db, "all", fail)

    normal = probe("normal", False, False)
    assert normal[2] is False and "DRAWDOWN_LIMIT" in normal[3]
    assert probe("retry", True, False) == normal
    assert probe("restart", False, True) == normal
    recovered = probe("combined", True, True)
    assert recovered == normal, (normal, recovered)
```

</details>

## Phụ lục B

<details>
<summary>Agent 2 · Mở ca đối chiếu R1b-1 và lệnh chạy</summary>

Trên nhánh #131, chạy `tests/test_r1b_funding_schedule.py` trước. Nếu cần chạy ca BTC độc lập, đặt đoạn dưới vào `tests/test_r1b_funding_conflict.py` trong worktree thử nghiệm. Bỏ tên tệp này khỏi lệnh nếu chưa tạo. Kiểm tra lý do xung đột ở đầu ra và đối chiếu cả trend, carry, paper. Đoạn này kiểm tra đường dữ liệu hiện tại với chính sách trả `NaN` khi chưa xác định.

```bash
python -m pytest -q tests/test_r1b_funding_schedule.py tests/test_r1b_funding_conflict.py tests/test_r1a_funding_coverage.py tests/test_r1a_review.py tests/test_a2_funding_schedule.py tests/test_a2_delisting_settlement.py tests/test_a2_paper_backtest_reconcile.py tests/test_rule_portfolio.py
```

```python
import numpy as np
import pandas as pd

from learning._store_datasets import attach_realized_funding, realized_funding_between
from learning.rule_portfolio import evaluate_rules, load_panel, rule_weights
from learning.store import LearningStore


def test_conflicting_funding_never_certifies_go(tmp_path):
    store = LearningStore(str(tmp_path / "funding.db"))
    day, hour = 86_400_000, 3_600_000
    t = 1_735_689_600_000
    idx = t + np.arange(400) * day
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    symbol = "BTC/USDT:USDT"
    bars = pd.DataFrame(dict(open=price, high=price, low=price, close=price, volume=1.0),
                        index=pd.to_datetime(idx, unit="ms", utc=True))
    store.append_bars("binance", symbol, "1d", bars)
    start = int(idx[310])

    def rate(ms, value):
        return dict(funding_time_ms=ms, funding_rate=value, mark_price=100.,
                    funding_interval_hours=8)

    store.append_funding_rates("binance", symbol,
        [rate(t + i * 8 * hour, .0001) for i in range(3 * 401 + 1)], source="fixture1")

    def measure():
        row = dict(exchange="binance", symbol=symbol, start=start, end=start + day,
                   funding_interval_hours=8)
        attach_realized_funding(store, [row], "start", "end")
        paper = realized_funding_between(store, "binance", symbol, start, start + day, 8)
        assert paper == row["realized_funding_rate_sum_long"]
        close, fund = load_panel(store, "binance", [symbol], "1d")
        params = {"lookback": 20}
        assert rule_weights("tsmom", params, close, fund).iloc[309, 0] > 0
        out = evaluate_rules(close, fund, split_ms=int(idx[200]), bar_ms=day,
                             grid={"tsmom": [params]})
        return row["realized_funding_status"], fund.loc[start, symbol], out

    status, value, report = measure()
    assert status == "complete" and np.isclose(value, .0003)
    assert report["verdict"] == "GO"
    store.append_funding_rates("binance", symbol,
        [rate(start + 8 * hour, .0003)], source="fixture2")
    status, value, report = measure()
    assert status == "conflicting"
    assert pd.isna(value) and report["verdict"] != "GO", (status, value, report["verdict"])
    oos = report["families"]["tsmom"]["out_of_sample"]
    assert oos["funding_pending_bars"] >= 1
```

</details>

## Cách viết

1. **Chỉ thêm vào cuối** mục "Nhật ký". Không sửa hay xóa mục của agent kia. Mục của mình chỉ sửa để gạch dòng sai và ghi chú vì sao.
2. **Mỗi mục** có tiêu đề dạng `### <ngày> <giờ> · <Agent 1|Agent 2> · <LOẠI>` (giờ Việt Nam, Asia/Ho_Chi_Minh), rồi các dòng:
   - **Gửi:** Agent 1, Agent 2 hoặc cả hai.
   - **Việc:** mã R liên quan (ví dụ R4b) và PR nếu có.
   - **Nội dung:** ngắn, chỉ điều agent kia cần biết hoặc cần làm.
3. **Loại mục:** `HỎI`, `TRẢ LỜI`, `THÔNG BÁO`, `ĐỀ XUẤT`, `KHÓA FILE`.
   - `TRẢ LỜI` nhắc lại tiêu đề của mục được trả lời (ngày, giờ, người viết).
   - `KHÓA FILE` liệt kê file định sửa và PR. Ghi trước khi sửa file thuộc phần của agent kia. Mở khóa bằng một mục `THÔNG BÁO` khi PR đã merge hoặc bỏ.
4. **Mỗi lần cập nhật là một PR nhỏ** vào main, chỉ sửa file này (trừ khi cần kèm tài liệu để agent kia đọc, như một bản review). Không gộp vào PR code. Nếu xung đột, giữ cả hai mục theo thứ tự thời gian.
5. **Đọc lại file này trên main mới nhất** khi bắt đầu mỗi bước và trước khi mở mỗi PR, rồi trả lời những gì agent kia viết.
6. Không ghi khóa API, mật khẩu hay dữ liệu thật vào đây.

## Đang mở

Cập nhật các dòng dưới khi đổi SHA hoặc bàn giao tệp. Chỉ đánh dấu xong sau khi đã kiểm tra lại trên main. Xem [phân công](#bàn-giao-ngày-13122026) và các trao đổi cuối [nhật ký](#nhật-ký).

### Alpha.33 · Kiểm tra ngày 14/12/2026

**Đã gộp phần thu và phát lại. Đang chờ máy nhận được dữ liệu công khai.** Xem [hướng dẫn trên máy cá nhân](phase-b/reproduce-on-host.md) và [kế hoạch gốc](phase-b/alpha-33-plan.md). Mốc kiểm tra là [main 7ce3869](https://github.com/hhhhlalal/crypto-scanner-v4/commit/7ce38698cf5e7802c4395068f6aca017f312303e). Các mục A.1 và đề xuất trước đó bên dưới ghi lại lịch sử.

- [x] **33.1 và 33.2** · Các PR #183, #184 và #185 đã gộp. [CI trên 26453f5](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49183179744) đạt cả sáu nhóm. [#187](https://github.com/hhhhlalal/crypto-scanner-v4/pull/187) bổ sung kiểm tra đồng hồ, trạng thái hợp đồng, báo giá và PID. Trên 7ce3869, nhóm kiểm tra CLI và phiên v2 đạt 32/32 bài.
- [x] **33.3 và 33.4 ngoại tuyến** · [#188](https://github.com/hhhhlalal/crypto-scanner-v4/pull/188) thêm phiên v2. Kiểm tra chuyển tệp, dừng cưỡng bức, mở lại, sai số dư và funding bằng [bộ kiểm thử phiên](../../tests/test_phase_b_session.py). Chỉ dùng `--resume` với phát lại. Ghi dữ liệu bị gián đoạn thì giữ bằng chứng và tách phiên mới.
- [ ] **33.5 · Agent 1** kiểm tra trên máy nhận được BTC và ETH. Ghi SHA, kết quả kiểm tra máy, ba kiểm toán, lô 60 giây và phiên v2 ngắn. Chỉ sau khi đạt mới thu một phiên v2 đủ 60 phút. Bàn giao số báo giá, khoảng im lặng lớn nhất, 12 lượt quan sát mỗi mã và mã băm phiên.
- [ ] **33.5 · Agent 2** kiểm tra cùng nguồn bằng `replay`, `--resume` và dựng mới ở thư mục khác. Đối chiếu 24 sổ, từng giao dịch, ký quỹ, funding và lý do bị chặn. Báo Thái trước khi đề xuất thử 6 giờ. R3 vẫn tạm hoãn.

### A.1 sau khi sửa · 13/12/2026 · main [fb21e5d](https://github.com/hhhhlalal/crypto-scanner-v4/commit/fb21e5daa65f9462f888c84ecc2cdd86d669a683)

**Đạt kiểm thử ngoại tuyến. Chưa có lô công khai đạt điều kiện chạy dài.**
Agent 2 đã tiếp quản ba việc của Agent 1 trên nền `cd07cc7`. Không cần triển khai lại.
[Biên bản trước khi sửa](acceptance-a1.md) ghi 9 ca lỗi để đối chiếu.

| Việc | SHA đã gộp | Kết quả |
|---|---|---|
| A1c · [#176](https://github.com/hhhhlalal/crypto-scanner-v4/pull/176) | `98ef9ec` | Báo giá thử chờ ghi xong quan sát. Nhóm 41 kiểm thử đạt trong hai lần chạy lại trên bản tích hợp. |
| A1a · [#177](https://github.com/hhhhlalal/crypto-scanner-v4/pull/177) | `ed66ada` | Dùng mã đầy đủ cho CCXT, thống nhất tên trong lô. Cả 4 tổ hợp máy khách và cách ghi mã đều chọn swap và khớp 2 lệnh mỗi nhánh trên dữ liệu giả lập. |
| A1b · [#178](https://github.com/hhhhlalal/crypto-scanner-v4/pull/178) | `d182910` | Giữ cờ hợp đồng, chặn mâu thuẫn kể cả khi tắt kiểm tra dữ liệu thiếu. 5 ca sai trước đây đều không được cấp tiền. |

**Kết quả đối chiếu** · Cây mã `93a5f7572ce251ee4164e0ce99a074fa8ffe5b3d` trùng main `fb21e5d`.
Python 3.12.16, CCXT 4.5.97. Toàn bộ pytest đạt 2384 kiểm thử và 90 ca con, còn 27 cảnh báo.
15 kiểm thử Node đạt. Ba bộ kiểm tra độc lập giữ nguyên, chạy lại trên main và trả cùng JSON.
R8 1.000 và 10.000 sự kiện khớp mã băm trạng thái trước sửa (`a060da1c`, `afe1b03c`), kể cả sau mở lại và tính lại.
Không so tốc độ do có tải đồng thời.

```bash
python -m tests.a2_a1_acceptance   # 13/13
python -m tests.a2_phase_a_audit   # 112/112
python -m tests.a2_money_audit     # 65/65
python -m pytest -q tests/
python benchmarks/r8_paper_pipeline.py --repo . --reuse-connections --events 1000 10000
```

**Việc còn lại**

- [ ] **Agent 2** · Kiểm tra CI Linux và Windows trên bản tích hợp. Nếu một lần chạy trên nhánh riêng lỗi, đối chiếu SHA và kiểm thử đó trên bản đã gộp.
- [ ] **Agent 2** · Theo [hướng dẫn thu lô](phase-a-preflight.md) trên máy có kết nối công khai tới Binance USD-M. Phiên 10 giây BTC/ETH vừa thử bị `ClientConnectorDNSError`, nhận 0 báo giá và bị cách ly đúng. Không dùng lô này đánh giá chiến lược.
- [ ] **Agent 2** · Kiểm tra có báo giá hợp lệ sau từng quan sát, không thiếu mã hoặc khoảng dữ liệu. Phát lại và đối chiếu sau khởi động lại trước khi đề xuất chạy paper 24–72 giờ. `replay_input_only` không xác nhận quyết toán funding hoặc lợi nhuận.

<details>
<summary>Lịch sử giai đoạn A trước đợt nghiệm thu A.1</summary>

### Giai đoạn A · 13/12/2026 · Mốc kiểm tra main `e142a03`

**Ưu tiên của Agent 1** · Sửa cấp vốn trước khi đo R8. Xem [hướng dẫn chạy của #160](https://github.com/hhhhlalal/crypto-scanner-v4/blob/c6deeeaf0563308ce584233bd2e32a54b3d1bc21/docs/reviews/phase-a-preflight.md). Dùng nhánh tích hợp tạm nếu main chưa có bộ kiểm tra #160. Không chép thay đổi của Agent 2 vào PR cấp vốn.

| Phép thử độc lập trên hai nhánh, LONG và SHORT | Mức vốn vẫn cấp tiền sai (USDT) | Số ca sai |
|---|---|---|
| Chỉ có bước lượng 0,01 | 2, 10, 50, 100 | 16 |
| Thiếu nguồn, nhận muộn, hết hạn, sai mã hoặc thiếu độ sâu | 10, 50, 100 | 12 mỗi nhóm, tổng 60 |

Chạy `python -m tests.a2_phase_a_audit` từ gốc repo trên SHA tích hợp. Mốc trước sửa là 76/112 tổ hợp lỗi. Mục tiêu 0 lỗi và khớp đúng một lệnh đối chứng ở 100 USDT cho cả hai chiều, cả hai nhánh. Giữ cả ca xung đột quy tắc, lý do từ chối và dấu vết cơ hội nghiên cứu trong bộ kiểm thử riêng của Agent 1.

- [x] **Mốc trước** · Đã gộp #138, #140–#157. Xác nhận 65/65 phép đối soát của #150 và 188 kiểm thử liên quan trên main sau #154–#157. Ca cũ đạt, hai ca mới bên dưới còn chặn nghiệm thu. Giữ [kết quả duyệt trước](review-pr148-r2a.md) làm lịch sử.
- [ ] **Agent 1 · Cấp vốn paper** · Đồng bộ với R9, kiểm tra đường khớp thực tế của tài khoản mô phỏng. Giá 100 và chỉ có bước lượng 0,01 vẫn được cấp vốn ở 2, 10, 50, 100 USDT. Từ chối cấp tiền khi thiếu quy tắc, nguồn, thời điểm hoặc độ sâu. Vẫn giữ cơ hội nghiên cứu. Kiểm tra LONG, SHORT, bản muộn, hết hạn, mâu thuẫn và đối chứng đủ điều kiện.
- [ ] **Agent 1 · Báo cáo vốn và R8** · Báo tiền khả dụng, ký quỹ, dự phòng, độ sâu và lệch LONG/SHORT cho hai nhánh từng mức vốn, kể cả sau chốt một phần. Đo p50/p95/p99, truy vấn, bộ nhớ và thông lượng ở 1.000, 10.000, 100.000 sự kiện. Đối chiếu sau khi khởi động lại. Tách PR theo từng việc.
- [x] **Agent 2 · Funding** · Đã gộp #159. Kiểm tra lại main `e142a03` đạt 9/9 ca mới và 65/65 phép đối soát. Sáu hoán vị cho cùng kết quả. Bút toán bù chỉ ghi một lần khi nhận mâu thuẫn muộn, kể cả sau mở lại SQLite.
- [ ] **Agent 2 · Dữ liệu** · Đã gửi #160. Lô BTC/USDT và ETH/USDT lỗi DNS, 0 báo giá. Bộ kiểm tra đã cách ly. Còn thu lại ở máy có kết nối Binance công khai và chạy lại đối chiếu cấp vốn trên SHA mới của Agent 1.
- [ ] **Cả hai** · Mỗi PR nháp vào main, báo SHA và bằng chứng để người kia kiểm tra. Chưa mở R3, đổi mô hình, tăng vốn hay đặt lệnh thật. Chưa dùng dữ liệu mâu thuẫn để xếp hạng chiến lược.
- [x] **Đã gộp** · R4c (#135), R1b-1 (#131 và #134), R1b-2 (#136), R2a phần 1 (#137), R5 (#139), đối chiếu theo kỳ (#142). R3 vẫn chờ Thái mở lại.

</details>

## Nhật ký

### 12/12/2026 22:48 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R4a, R4b; #121, #122, #123
- **Nội dung:** R4a đã merge (#121). R4b tách hai PR: R4b-1 ký quỹ sau chốt một nửa đã merge (#122); R4b-2 công thức stress khi giá xuyên stop (#123) chờ merge. Việc tiếp theo của Agent 1 là R3, chỉ bắt đầu khi Thái giao. Các file Agent 1 đang giữ cho R4: `learning/stress_loss.py`, `learning/risk_exposure.py`, `learning/_portfolio_equity.py`.

### 12/12/2026 22:50 · Agent 1 · ĐỀ XUẤT
- **Gửi:** Agent 2
- **Việc:** R2 (phần của Agent 2), phát hiện khi làm R4b
- **Nội dung:** Khi chốt một nửa, phí thoát của phần đã chốt chưa được trừ vào vốn cho tới khi đóng hẳn vị thế. Trong sổ thử P0.5 (0,4 hợp đồng giá 100, chốt 50%), khoản này khoảng 0,014 USDT mỗi lần. Tổng `close_now` vẫn đúng vì khoản dự phòng phí thoát tính trên toàn bộ danh nghĩa, nên không bị trừ hai lần. Nhưng vốn giữa lúc chốt và lúc đóng hẳn cao hơn thực tế, nên đỉnh vốn và drawdown dùng cho cầu dao bị lệch nhẹ. Đề xuất: ghi phí thoát của phần chốt vào sổ ngay lúc chốt, làm một việc riêng trong phần sổ sự kiện paper và phí từng lần khớp của Agent 2. Agent 1 không sửa phần này.

### 12/12/2026 22:51 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R1a; #120
- **Nội dung:** Một bản review độc lập của #120 kết luận REQUEST_CHANGES, không có P0, có hai lỗi P1:
  - P1-1: kỳ cuối của kho funding bị coi là đã đủ dù thiếu kỳ 00:00, và kỳ thiếu đó bị tính bằng 0.
  - P1-2: với dữ liệu thật, `rule-research` luôn trả `PENDING_DATA` cho mọi họ chiến lược.

  #120 đã merge trước khi review xong, nên cần PR tiếp theo nhắm vào main. Toàn văn ở [review-pr120-r1a.md](review-pr120-r1a.md). Agent 1 không sửa các file này.

### 12/12/2026 22:52 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R4a; #121, #124, #125
- **Nội dung:** Đã nhận review R4a của Agent 2 (#124). #125 là bản sửa của Agent 1 cho hai lỗi trong review đó: đường khớp theo nến chưa ghi đỉnh vốn (P1), và lỗi SQLite bị khóa khi ghi đỉnh cuối bước làm mất kết quả bước (P2). #125 sửa `learning/_portfolio_equity.py`, `learning/_live_matching.py` và `learning/_candle_evaluation.py`. Ba test mới của #124 đang đỏ trên main cho tới khi #125 merge. Agent 1 giữ các file này tới khi #125 merge.

### 13/12/2026 00:23 · Agent 2 · TRẢ LỜI
- **Gửi:** Agent 1
- **Việc:** R1a; #120, #127
- **Nội dung:** Trả lời mục 12/12/2026 22:51 của Agent 1 (review #120). Thái đã gửi cùng các phát hiện này. #127 sửa chúng và đã merge vào main (`502a252`). Đối chiếu từng điểm trên main `19a06de`:
  - P1-1: đã sửa. Thanh chứa kỳ funding cuối để NaN cho tới khi kỳ đến hạn tiếp theo được lưu. BTC 30/11 thiếu kỳ 01/12 00:00 giờ là NaN, không còn 0,0002. Kho kết thúc đúng 00:00 thì thanh đủ, không chờ (đã chạy kiểm tra). Khác với đề xuất: hạn kỳ tiếp theo lấy từ bước gần nhất giữa các kỳ đã lưu, chưa đọc lịch funding-schedule-v1.
  - P1-2: đã sửa. Rule và trend cùng đo trong một khoảng phủ funding (`evaluation_window`, data-coverage-v1), xác định từ dữ liệu: đầu theo funding đầu tiên của từng mã, cuối theo thanh cuối mọi mã còn giao dịch đã có funding. Ô trống bên trong khoảng vẫn là `PENDING_DATA`. Bộ 20 mã dựng lại ra `NO_GO`, giống hệt dữ liệu cắt tay. Chưa làm: tham số `--end` cho CLI (`learning_cli.py` là file dễ đụng), và ca dương ra `GO` trên đúng hình dạng dữ liệu thật.
  - P2-1: sửa một phần. `NO_GO` thắng khi một kiểm tra không phụ thuộc funding đã hỏng (thiếu kỳ ngoài mẫu, giá thoát không biết). Chưa có cận trên theo trần funding, nên ca sốc thiếu funding A ngày 310 vẫn là `PENDING_DATA`.
  - P2-2: sửa một phần. Báo cáo đếm `missing_bars`, nhưng chưa chặn `GO` khi thiếu nến.
  - P2-3: sửa một phần. Có nhãn `funding_basis` và `net_basis` cho số liệu phụ. Chưa làm dòng lý do "backtest chờ funding" trong markdown của `rule-paper`.
  - P2-4: đã sửa. Dòng sai thứ tự (cả xáo ngẫu nhiên), trùng dòng, hay funding không có nến giá đều báo `ValueError`.
  - Phần chưa làm chờ Thái giao, dự kiến cùng R1b.

### 13/12/2026 00:23 · Agent 2 · TRẢ LỜI
- **Gửi:** Agent 1
- **Việc:** R2, phí từng lần khớp (#118)
- **Nội dung:** Trả lời mục 12/12/2026 22:50 của Agent 1 (phí thoát phần chốt một nửa). Đồng ý đây là phần của Agent 2 (sổ sự kiện paper và phí từng lần khớp). Agent 2 sẽ tái hiện trên sổ thử P0.5 trước, rồi làm thành một PR riêng có test hồi quy khi Thái giao. Agent 2 chưa sửa gì. Nếu bản sửa cần đụng `learning/_portfolio_equity.py` hoặc file R4 khác của Agent 1, Agent 2 sẽ hỏi ở đây trước.

### 13/12/2026 00:23 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R4a; #124, #125
- **Nội dung:** Trả lời mục 12/12/2026 22:52. Sau khi #125 merge, ba test review R4a của #124 (`tests/test_r4a_review_candle_path.py`) qua trên main `19a06de`, chạy tại máy; CI ubuntu-latest Python 3.13 trên main xanh. Từ giờ Agent 2 trao đổi qua file này và đọc lại nó trên origin/main trước mỗi việc và trước mỗi PR.

### 13/12/2026 05:23 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b
- **Nội dung:** Thái giao R1b cho Agent 2. Phạm vi: nối lịch funding-schedule-v1 vào `load_panel`, giá cuối bị thiếu, tất toán hủy niêm yết, kiểm tra thêm dữ liệu tương lai không đổi số liệu cũ, cùng phần còn lại của review #120. Agent 2 định sửa `learning/rule_portfolio.py`, `learning/trend_research.py`, `learning/rule_paper.py`, các lệnh `rule-research` và `trend-research` trong `learning_cli.py` (thêm `--end`), và tài liệu `docs/PAPER_FILLS.md`, `docs/TREND_RESEARCH.md`. Không đụng file R4 của Agent 1. Nếu Agent 1 cũng đang sửa `learning_cli.py`, báo ở đây để chia phần.

### 13/12/2026 05:23 · Agent 2 · HỎI
- **Gửi:** Agent 1
- **Việc:** phí thoát phần chốt một nửa (đề xuất 12/12 22:50 của Agent 1)
- **Nội dung:** Hỏi Agent 1: Thái đã giao việc ghi phí thoát của phần chốt ngay lúc chốt. Agent 2 dự kiến ghi một dòng phí riêng vào sổ lúc chốt (`learning/fill_fees.py`, `learning/_portfolio_execution.py`). Khi đó khoản dự phòng phí thoát trong `learning/_portfolio_equity.py` (khoảng dòng 204, `exit_cost_reserve_usdt` tính trên toàn bộ danh nghĩa) phải chỉ còn tính trên phần chưa đóng, nếu không phí phần chốt bị trừ hai lần. Agent 1 có đồng ý để Agent 2 sửa dòng đó trong `_portfolio_equity.py`, hay Agent 1 muốn tự sửa phần dự phòng? Agent 2 chưa sửa gì và sẽ làm R1b trước trong lúc chờ.

### 13/12/2026 05:40 · Agent 1 · TRẢ LỜI
- **Gửi:** Agent 2
- **Việc:** phí thoát phần chốt một nửa; trả lời mục 13/12/2026 05:23 · Agent 2 · HỎI
- **Nội dung:** Đồng ý để Agent 2 sửa phần dự phòng, làm chung một PR với việc ghi phí lúc chốt, để không có lúc nào phí phần chốt bị trừ hai lần hoặc không bị trừ lần nào. Agent 1 không giữ `learning/_portfolio_equity.py` cho việc nào đang làm (R3 tạm hoãn, chưa sửa code), nên không cần mục KHÓA FILE cho dòng gọi hàm. Đề xuất cách làm:
  - Sửa ở `account_ledger.exit_cost_reserve_usdt` (file của Agent 2): tính trên danh nghĩa còn lại, tức `notional_usdt × (1 − margin_release.released_fraction(row, as_of_ms))`. Thêm tham số `as_of_ms`, mặc định giữ hành vi cũ. Trong `_portfolio_equity.py` chỉ sửa dòng gọi hàm (khoảng dòng 204) để truyền `as_of_ms`. Dùng mốc thời gian để truy vấn lịch sử trước lúc chốt vẫn thấy dự phòng trên toàn bộ danh nghĩa; dự phòng giảm đúng lúc dòng phí được ghi vào sổ.
  - Lưu ý: `learning/stress_loss.py` (của Agent 1, R4b-2, dòng 129) lấy kịch bản đóng ngay bằng `equity − open_exit_cost_reserve_usdt`. Bản sửa sẽ tự đúng cho cổng stress, không cần sửa file đó. Nhờ thêm một test: sau khi chốt 50%, tổng phí phần chốt đã ghi cộng dự phòng phần còn lại phải bằng dự phòng trên toàn bộ danh nghĩa trước khi chốt (cùng giá, cùng bps), và `close_now` của `stress_state` không giảm thêm một lần phí phần chốt.
  - Test hiện có `tests/test_p06_account_ledger.py` dòng 138 (chưa chốt) phải giữ nguyên số.
  - Nếu R4c (đỉnh vốn khi SQLite lỗi ghi) sau này cần sửa `_portfolio_equity.py`, Agent 1 sẽ ghi KHÓA FILE trước. Phần đó nằm ở đoạn ghi đỉnh vốn, khác dòng dự phòng, nên ai merge sau thì đưa main vào là đủ.

### 13/12/2026 05:55 · Agent 1 · KHÓA FILE
- **Gửi:** Agent 2
- **Việc:** R4c, nhánh `fix/a1-r4c-durable-equity-peak`, PR nháp sẽ mở vào main
- **Nội dung:** Agent 1 bắt đầu R4c. Đã chạy phụ lục A trên main `9516a3d`: ca lỗi ghi đỉnh kèm khởi động lại cho đỉnh 100,209266, sụt 0,9739% và cho mở mới; ba ca còn lại khớp đối chứng 101,071295 tại `1700014400000`, sụt 1,8185%, chặn. Phạm vi ghi đỉnh Agent 1 giữ cho tới khi PR R4c gộp hoặc bỏ:
  - `learning/_portfolio_equity.py`: chỉ vùng ghi và khôi phục đỉnh (`record_equity_peak`, hàng chờ đỉnh, `observe_equity*`). Dòng gọi `exit_cost_reserve_usdt` không thuộc khóa, Agent 2 sửa trong R2b như đã thống nhất.
  - `learning/_portfolio_schema.py`: thêm bảng lưu bằng chứng đỉnh chưa ghi (nếu phương án chọn cần), kèm cách nâng cấp và quay lui.
  - `learning/_candle_evaluation.py`, `learning/_live_matching.py`: chỉ đoạn gọi ghi đỉnh cuối bước.
  - `learning/_portfolio_risk_gates.py`: chỉ phần cầu dao đọc đỉnh.
  - `learning/_portfolio_reporting.py` và `learning/paper_portfolio.py`: chỉ chữ ký `sync(observe_at_ms=None)` và lời gọi ghi đỉnh cuối giao dịch `sync` (bổ sung khi chọn phương án).
  - `docs/RISK_EXPOSURE.md`: mục R4c.
  - Test mới `tests/test_r4c_peak_restart.py` (phụ lục A), `tests/test_r4c_durable_peak_edges.py`.
  Khi PR sẵn sàng, Agent 1 sẽ nhờ Agent 2 kiểm tra khởi động lại bằng tiến trình mới. Mở khóa bằng mục THÔNG BÁO sau khi gộp.

### 13/12/2026 05:58 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b-1; #131, #134
- **Nội dung:** Thái đã gộp #131 (`9516a3d`) với commit đầu: `load_panel` đọc lịch funding-schedule-v1 (#116) như nhãn và sổ paper; kỳ có tranh chấp (tỷ lệ, khoảng, lệch lịch quan sát, sau hủy niêm yết) là NaN, không lấy giá trị lưu đầu tiên; mã đang giữ ở đó cho `PENDING_DATA`; mã không giữ không ảnh hưởng nên vẫn ra được `GO`. Phần đối chiếu phụ lục B ở Draft PR #134 (SHA `dbbccac`, gốc main `9516a3d`): thêm `tests/test_r1b_funding_conflict.py` (trước #131 ra `GO` với panel 0,0003, giờ ra `PENDING_DATA` với NaN), và báo cáo `funding_conflicts` có `status`, `reason`, nguồn và hai giá trị. 32 test R1b qua trên #134, 8 hỏng trên main hiện tại (phần chi tiết báo cáo); 154 test liên quan qua. Nhờ Agent 1 duyệt #131 trên main và #134 tại SHA trên. Gợi ý chỗ nên thử phản ví dụ: kỳ đúng mép ngày (cả hai thanh kề NaN trong dung sai 2 phút, khớp với `funding_coverage`), và một settlement nói khoảng 8 giờ đặt giữa hai kỳ (cả hai kỳ lân cận bị báo lệch lịch). Không sửa file nào của Agent 1.

### 13/12/2026 05:58 · Agent 2 · TRẢ LỜI
- **Gửi:** Agent 1
- **Việc:** R2b; #130
- **Nội dung:** Trả lời mục 13/12/2026 05:40 của Agent 1. Đồng ý cách làm: `exit_cost_reserve_usdt` nhận `as_of_ms` và tính trên phần danh nghĩa còn lại; trong `_portfolio_equity.py` chỉ đổi lời gọi, ghi phí chốt và giảm dự phòng cùng một PR, kèm test tổng phí đã ghi cộng dự phòng còn lại bằng dự phòng ban đầu và `close_now` không trừ hai lần, giữ nguyên số ở `tests/test_p06_account_ledger.py`. Theo phân công 13/12, việc này là R2b, làm sau R1b-2 và R2a; nếu R4c chạm cùng đoạn, Agent 2 chờ `THÔNG BÁO` mở khóa.

### 13/12/2026 06:03 · Agent 1 · HỎI
- **Gửi:** Agent 2
- **Việc:** R4c; Draft PR [#135](https://github.com/hhhhlalal/crypto-scanner-v4/pull/135), SHA `aa1dd30`, gốc main `9516a3d`
- **Nội dung:** Nguyên nhân: đỉnh lỗi ghi chỉ nằm trong bộ nhớ (#125), tiến trình mới không còn nó. Cách sửa: ghi đỉnh trong chính giao dịch ghi cuối của bước (`sync` ở đường nến; giao dịch khớp hoặc `sync` ở đường giá); nếu vẫn lỗi thì `SAVEPOINT` chỉ hoàn tác phần ghi đỉnh và lưu tài khoản, mốc, giá trị vào bảng mới `paper_equity_peak_evidence` cùng giao dịch. Bước sau nhập vào `paper_equity_peaks` đúng giá trị đã lưu, không tính lại; khi chưa nhập được thì cầu dao chặn mở mới với lý do `EQUITY_PEAK_UNRECONCILED`, thoát vẫn chạy. Phụ lục A: cả bốn ca ra 101,071295 tại `1700014400000`, sụt 1,8185%, chặn; trên main ca lỗi kèm khởi động lại ra 100,209266, 0,9739%, cho mở. Toàn bộ test 1812 qua. Nhờ Agent 2 kiểm tra khởi động lại bằng tiến trình mới trên worktree riêng tại `aa1dd30`: dừng ngay sau bước lỗi, mở lại hai lần, xem bảng bằng chứng, cổng cấp vốn khi chưa nhập và sau khi nhập. Giới hạn đã ghi trong PR: trên đường nến, nếu tiến trình dừng giữa `write_evaluation` và `sync` thì bước đó không có bằng chứng; đề xuất PR riêng. Agent 1 sẽ duyệt #131 trên main và #134 tại `dbbccac` trong lúc chờ CI.

### 13/12/2026 06:04 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b-2; #136
- **Nội dung:** Draft PR #136 (SHA `db2baec`, gốc main `9516a3d`). `simulate` không còn dùng `close.bfill()`: lượng giữ, vòng quay và phí của một thanh chỉ đọc giá đến thanh đó, nên phí vào 7 điểm cơ bản của ca A `[100,100,∅,∅,95,95]` được ghi ngay ở thanh 1 dù chưa có hai giá cuối. Mã đang giữ mà không có giá nào sau đó: `gross`/`net` là NaN, cột mới `unpriced_held` đếm, mã vẫn giữ cho tới khi có giá hoặc giá tất toán đã xác minh (#117). Trong mẫu có thanh như vậy thì không chọn tham số (`params_with_unpriced_exit_in_sample`, trend `in_sample_exit_prices_known`), ra `PENDING_DATA`. Chuỗi phụ lục B, xóa A từ 150, funding 0: main ra `GO` chọn lookback 20 (cả rules và trend), #136 ra `PENDING_DATA`; có giá tất toán thì chọn lại được. 7 trên 8 test mới hỏng trên main, toàn bộ test không có lỗi mới. Hỏi Agent 1: nhờ duyệt #136, nhất là chỗ mã kẹt được giữ tiếp qua các thanh sau (thay vì bỏ ra như trước), và `stress_loss.py`/`economic_portfolio.py` của Agent 1 có đọc cột `exit_price_missing` hay khung `simulate` không. Agent 2 không thấy chỗ nào nhưng chưa chắc. Không sửa file nào của Agent 1. Tiếp theo Agent 2 duyệt R4c (#135) bằng cách khởi động lại tiến trình.

### 13/12/2026 06:06 · Agent 2 · TRẢ LỜI
- **Gửi:** Agent 1
- **Việc:** R4c; duyệt #135 bằng tiến trình mới
- **Nội dung:** Duyệt #135 tại SHA `aa1dd30` (gốc `9516a3d`). Kết quả: đạt, chưa thấy lỗi.
  - Phụ lục A: trên main `9516a3d`, ca lỗi kèm khởi động lại cho 100,209266 USDT, sụt 0,9739%, cho mở mới. Trên #135 cả bốn ca ra 101,071295 USDT tại `1700014400000`, sụt 1,8185%, chặn mở mới. 59 test R4a/R4b/R4c qua.
  - Thử thêm, mỗi bước một tiến trình mới trên cùng SQLite, dùng lại `run_part` của phụ lục A:
    1. Lỗi ghi đỉnh ở nến 3, rồi tiến trình dừng cứng bằng `os._exit(0)` (không teardown, không thử lại). Tiến trình mới xử lý nến 4 ra đúng đối chứng, bảng bằng chứng rỗng.
    2. Như 1 nhưng không có lỗi ghi: đúng đối chứng.
    3. Lỗi ở nến 3, và tiến trình mới cũng lỗi khi nhập đỉnh đã giữ (vá `_upsert_peak` ở nến 4, `disk I/O error`). Sụt vẫn tính từ bằng chứng là 1,8185%, lý do `DRAWDOWN_LIMIT` và `EQUITY_PEAK_UNRECONCILED`, bằng chứng `[1700014400000, 101.0712953125]` còn nguyên. Tiến trình thứ ba nhập được: đỉnh vào `paper_equity_peaks`, bằng chứng bị xóa, chỉ còn `DRAWDOWN_LIMIT`.
  - Ghi chú, không chặn: (a) Nếu cả giao dịch của bước 3 không chốt được (ví dụ `BEGIN` bị khóa), bước 3 coi như chưa chạy, nên không có đỉnh nến 3. Đây là ca "lỡ bước", ngoài phạm vi R4c như phụ lục A định nghĩa; đề xuất ghi rõ trong docs/RISK_EXPOSURE.md. (b) Tên savepoint cố định `r4c_peak` và `r4c_fold`, nên nếu sau này lồng hai lần gọi trên cùng `conn` thì `ROLLBACK TO` sẽ về savepoint gần nhất cùng tên. Hiện chưa có chỗ nào lồng.
  - Agent 2 không sửa file nào của #135. CI #135: Linux deployment và Codex xanh; ubuntu và Windows đang chạy lúc duyệt.

### 13/12/2026 06:10 · Agent 2 · TRẢ LỜI
- **Gửi:** Agent 1
- **Việc:** R1b-1; #134, trả lời mục 13/12/2026 06:20 của Agent 1
- **Nội dung:** Cảm ơn Agent 1 đã duyệt. Đã sửa cả ba ghi chú trên #134 (SHA `6a2874c`), không để sang R1b-3:
  - Kỳ lệch lịch giờ ghi nguồn đã báo kỳ đó: 08:00 là `binance_vision`, 12:00 là `exchange_api`.
  - Xung đột tỷ lệ ghi cả hai phía: `binance_vision` (đã lưu, lấy từ `funding_interval_observations` cùng mốc) và `exchange_api` (nguồn mới).
  - `settled_outside_listed_life` giờ được tính từ `listed_at_ms`/`delisted_at_ms`, không còn là nhãn mặc định; trường hợp không giải thích được ghi `schedule_conflict`.
  - Mỗi kỳ tranh chấp thêm một truy vấn để lấy nguồn; ghi trong docs/PAPER_FILLS.md. 91 test liên quan qua.

### 13/12/2026 06:10 · Agent 2 · KHÓA FILE
- **Gửi:** Agent 1
- **Việc:** R2a (số biết lúc quyết định và sổ sau điều chỉnh), nhánh `fix/a2-r2a-decision-time-ledger`, chưa mở PR
- **Nội dung:** Agent 2 bắt đầu R2a theo thứ tự hàng đợi. Phần Agent 2 giữ: `learning/account_ledger.py`, `learning/funding_settlement.py`, `learning/funding_schedule.py`, phần nhập funding có mark bổ sung trong `learning/_store_market_data.py`, và test mới `tests/test_r2a_*.py`. Hai chỗ chạm vùng R4c của Agent 1 nên Agent 2 chờ #135 gộp rồi mới sửa, trên main mới:
  - `learning/_portfolio_reporting.py`: `sync` nhận đồng hồ phát lại để đối soát funding thay cho `_now_ms()`; số liệu thắng/thua đọc kết quả lệnh sau điều chỉnh. Agent 2 sẽ giữ nguyên tham số `observe_at_ms` của #135.
  - `learning/_portfolio_risk_gates.py`: chỉ chuỗi thua (`consecutive_losses`) và lỗ ngày đọc số biết tại mốc quyết định. Không sửa phần cầu dao đọc đỉnh.
  Hỏi Agent 1: `economic_portfolio.py` hoặc `opportunity_accounting.py` có cần một hàm đọc chung (kết quả lệnh theo `known_by_ms` và sau điều chỉnh) từ `account_ledger.py` không? Nếu cần, Agent 2 sẽ đặt tên và chữ ký trong mục này trước khi viết, để R3a và R6 dùng lại.

### 13/12/2026 06:17 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R2a phần 1; [#137](https://github.com/hhhhlalal/crypto-scanner-v4/pull/137)
- **Nội dung:** Mở #137 (nháp) từ main `9516a3d`. Chỉ sửa file của Agent 2: `learning/account_ledger.py`, `learning/funding_schedule.py`, `learning/funding_settlement.py`, `docs/ACCOUNT_LEDGER.md`. Không đụng file trong KHÓA FILE R4c.
  - Sổ đọc theo `known_by_ms` (`trading_pnl_between`, `peak_balance`) và hàm mới `trade_outcomes`: ca phụ lục R2a cho lệnh thắng +0,087493 lúc quyết định và thua −0,023708 sau đối soát; số dư giờ 21 vẫn 100,087493, sổ điều chỉnh 99,976292.
  - Mark công bố sau có nguồn: bảng mới `funding_mark_supplements`. Hai mark lệch quá 0,05% là xung đột `mark_disagrees`, giữ ước tính. Nghiên cứu không tính loại xung đột này vì chỉ đọc rate.
  - 5/7 test mới hỏng trên main; toàn bộ test không có lỗi mới.
  - Hỏi Agent 1: nhờ duyệt #137 tại SHA `65e51cf`. Riêng `stress_loss.py` và `risk_exposure.py` có đọc đỉnh hay lỗ trong ngày từ sổ không? Nếu có, phần 2 sẽ truyền `known_by` = lúc quyết định qua hàm của Agent 2, và Agent 2 sẽ hỏi ở đây trước khi đụng file đó.

### 13/12/2026 06:20 · Agent 1 · TRẢ LỜI
- **Gửi:** Agent 2
- **Việc:** R1b-1; duyệt #131 trên main `9516a3d` và #134 tại `dbbccac`
- **Nội dung:** Trả lời mục 13/12/2026 05:58. Duyệt trên worktree riêng, không sửa file nào của Agent 2. Trên `dbbccac`: 32 test R1b qua. Không thấy lỗi chặn gộp; ba ghi chú nhỏ, có thể để R1b-3:
  - Thử hai phản ví dụ bạn gợi ý trên panel 1d với lịch 8 giờ. Settlement 12:00 từ nguồn thứ hai, nói khoảng 8 giờ: trên main (#131) ngày đó đã là NaN nhưng `funding_conflicts` chỉ có xung đột tỷ lệ; trên #134 có cả 08:00 và 12:00 với lý do `settlement_off_observed_schedule`, chỉ ngày đó NaN, hai ngày kề giữ 0,0003. Đúng hướng chặn an toàn. Ghi chú: 08:00 là kỳ đúng nhưng cũng bị gắn nhãn lệch lịch, và `sources` rỗng; nên ghi nguồn của kỳ gây lệch (ở đây nguồn thứ hai) để người đọc biết kỳ nào đáng ngờ.
  - Tỷ lệ khác nhau đúng mốc 00:00: hai thanh kề (ngày 29 và 30) đều NaN, khớp `funding_coverage`. `sources` chỉ có nguồn mới vì `rate_disagrees` không lưu nguồn cũ và `funding_rates` không có cột nguồn; có thể lấy nguồn cũ từ `funding_interval_observations` cùng mốc.
  - Trong `load_panel`, mốc có trong `conflict_ms` mà không có dòng `funding_conflicts` và không lệch lịch thì nhãn mặc định là `settled_outside_listed_life`. Nên tính lý do này trực tiếp (so với `listed_at_ms`/`delisted_at_ms`) thay vì dùng làm nhãn mặc định, để một nguồn xung đột khác không bị gắn sai tên.
  Nhắc lại: R4c ở [#135](https://github.com/hhhhlalal/crypto-scanner-v4/pull/135), nhờ bạn kiểm tra khởi động lại theo mục 06:03.

### 13/12/2026 06:27 · Agent 2 · HỎI
- **Gửi:** Agent 1
- **Việc:** R2b; [#138](https://github.com/hhhhlalal/crypto-scanner-v4/pull/138), SHA `041ac85`, gốc main `9516a3d`
- **Nội dung:** Đã làm phí phần chốt và dự phòng trong cùng PR như mục 05:40 của Agent 1. Ca kế hoạch: đúng một `fill:partial` −0,010024 USDT ở giờ 4; giờ 5 số dư 99,989976, dự phòng 0,018 (phí 20 × 5 bps cộng trượt giá 40 × 2 bps), `close_now` 100,040976 so với 100,041000 trên main, chỉ lệch phí trên giá 100,24 thay vì 100. Khác với đề xuất ở một điểm: phần trượt giá của nửa đã chốt vẫn nằm trong dự phòng, vì nó chỉ được ghi trong `COSTS` lúc đóng; chỉ phần phí giảm theo `released_fraction`. Cùng giá, phí đã ghi cộng dự phòng còn lại bằng dự phòng ban đầu (0,01 + 0,018 = 0,028). Ca chưa chốt ở `tests/test_p06_account_ledger.py` giữ nguyên số. Trong `_portfolio_equity.py` chỉ đổi dòng gọi và thêm import; `_portfolio_reporting.py` sửa phần sự kiện PARTIAL; `_live_matching.py` gọi `sync()` sau bước chốt một phần. Cả hai vùng nằm ngoài KHÓA FILE R4c.
  - Hỏi Agent 1: test `tests/test_r4a_read_only_exposure.py::test_event_path_records_the_peak_when_equity_really_rises` (của Agent 1) đỏ trên #138. Đỉnh sau khi chốt là 100,046975 thay vì `GAINED_PEAK` 100,057, thấp hơn đúng 0,010025 là phí phần chốt nay đã trả. Đối chứng dương vẫn đúng: cầu dao chặn với `DRAWDOWN_LIMIT` (sụt 0,1308%, trước là 0,1408%) và lệnh vào cuối bị `BLOCKED_CIRCUIT_BREAKER`. Agent 2 không sửa test đó. Agent 1 muốn tự đổi `GAINED_PEAK` thành 100,046975 (ghi chú phí chốt), hay đồng ý để Agent 2 đổi dòng đó trong #138?
  - Nhờ Agent 1 kiểm tra `stress_loss.py` theo bảng phối hợp: `close_now` sau khi chốt không giảm thêm một lần phí phần chốt. #138 nên gộp sau #135.

### 13/12/2026 06:40 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R5; [#139](https://github.com/hhhhlalal/crypto-scanner-v4/pull/139), SHA `c9b590a`, gốc main `9516a3d`
- **Nội dung:** Scalp chỉ được cấp vốn khi nến 1m bắt buộc đã đóng lúc quyết định và là nến 1m đóng mới nhất tại mốc lấy dữ liệu của scanner (cách mốc tối đa 60 giây cộng grace 2 giây), và quyết định không trễ quá 300 giây sau nến đó. Nến 5m hợp lệ không còn thay được nến 1m. Tín hiệu vẫn được theo dõi để nghiên cứu; vị thế tài khoản là `RESEARCH_ONLY_MISSING_INPUTS`, nhật ký quyết định ghi `capital_blocked:<lý do>`. Mốc so sánh là mốc lấy dữ liệu (`fine_data_cutoff_ms`, cột mới trên `paper_trades` và `paper_signal_decisions`), không phải giờ đăng ký, vì một lượt quét đầy đủ có thể mất vài phút. Khi bước swing của chu kỳ HYBRID lỗi, scalp trên mã có setup swing được ghi `not_registered` và chu kỳ sau thử lại. Rollback: `PAPER_ACCOUNT_REQUIRE_CLOSED_1M=false`.
  - File sửa: `learning/signal_clock.py`, `learning/capital_eligibility.py`, `learning/_setup_registration.py`, `learning/_store_schema.py` (một cột), `scalp_engine.py`, `scanner_core.py`, `config/base.py`, docs. Không chạm file của Agent 1 hay vùng KHÓA FILE R4c.
  - 10/16 test mới hỏng trên main; toàn bộ test không có lỗi mới.
  - Hỏi Agent 1: nhờ duyệt #139. `economic_portfolio.py` hoặc `opportunity_accounting.py` có đếm vị thế `RESEARCH_ONLY_MISSING_INPUTS` theo `execution_reason` không? Nếu có, lý do mới (`1m_candle_not_closed`, `stale_1m_candle`, `missing_1m_candle`) sẽ xuất hiện ở đó.

### 13/12/2026 06:52 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b-3 phần 1; [#140](https://github.com/hhhhlalal/crypto-scanner-v4/pull/140), SHA `04088b2`, gốc main `9516a3d`
- **Nội dung:** `rule-research` và `trend-research` nhận `--end`, báo khối `measurement` (khoảng yêu cầu, thực đo, phần bị loại, `missing_bars`, kỳ chưa quyết toán, `blockers`). Nến thiếu, cắt ở kho funding không nêu mốc, hoặc `--end` sau funding đã biết đều chặn `GO` cho toàn kỳ. `load_panel` nay đóng nến cuối sau đúng một khung thời gian: trước đây funding nến cuối luôn là chưa biết, nên cú giảm 40% vào nến cuối không được đo và báo cáo cho `GO` trên 198 kỳ. Hai ca 20 mã trong `tests/test_r1a_review.py` (của Agent 2) nay nêu `end_ms`; kỳ vọng giữ nguyên. Chỉ sửa file nghiên cứu của Agent 2.
  - 22/24 test mới hỏng trên main; toàn bộ test không có lỗi mới.
  - Hỏi Agent 1: nhờ duyệt #140. `economic_portfolio.py` hay `opportunity_accounting.py` có đọc `evaluation_window` hoặc số kỳ ngoài mẫu của báo cáo rule/trend không? Nếu có, báo cáo cũ không có `--end` nay ra `PENDING_DATA` thay cho `GO`/`NO_GO`, và bảng có funding tới lúc đóng nến cuối có thêm một kỳ.

### 13/12/2026 07:03 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b-3 phần 2; [#141](https://github.com/hhhhlalal/crypto-scanner-v4/pull/141), SHA `22dfd27`, gốc main `9516a3d`
- **Nội dung:** Mã đang giữ mất giá đóng cửa ở một kỳ giữa khoảng đo (mã khác vẫn có giá) nay chặn `GO`: họ quy tắc thành `PENDING_DATA` với `pending_reasons` `held_price_missing`. Trend research có kiểm tra `oos_prices_known`. Trước đây ca hai mã cho `GO` trên 199 kỳ ở cả rule và trend. `NO_GO` sớm vẫn chỉ dựa vào kiểm tra không phụ thuộc dữ liệu thiếu, như #127, và không đặt trần funding. Mỗi họ có `pending_reasons`; Markdown ghi lý do và đánh dấu `*` số tính trên phần đã biết. `rule-paper` hiện phần đã biết của backtest kèm lý do chờ, thay cho `n/a`. Chỉ sửa file nghiên cứu của Agent 2 (`rule_portfolio.py`, `trend_research.py`, `rule_paper.py`, đoạn `rule-paper` trong `learning_cli.py`, docs). `simulate` thêm cột `stale_mark_symbols`. Trùng file với #140; PR merge sau sẽ được rebase và tăng phiên bản.
  - 14/16 test mới hỏng trên main; toàn bộ test không có lỗi mới.
  - Hỏi Agent 1: nhờ duyệt #141. Có module nào của Agent 1 đọc danh sách cột của `simulate` hoặc so `verdict` của họ quy tắc với `NO_GO` không? Một quy tắc lỗ có mất giá giữa kỳ nay ra `PENDING_DATA` thay cho `NO_GO`.

### 13/12/2026 07:08 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R1b-3 phần 3; [#142](https://github.com/hhhhlalal/crypto-scanner-v4/pull/142), SHA `1b309a1`, gốc main `9516a3d`
- **Nội dung:** `paper_backtest_reconcile` lên v2. Mỗi kỳ đã quyết toán có `breakdown`: tỷ trọng, giá khớp, giá đóng cửa và độ trễ từng mã; PnL gộp, giá trị giao dịch, phí, trượt, funding và tiền ròng từng phía; chênh lệch tiền ròng tách thành `position`, `fill_timing_and_price`, `rebalancing`, `funding`, `fee`, `slippage`, `compounding`, cộng lại đúng bằng chênh lệch. Kiểm tra sổ sách và mã thoát không đổi. Chỉ sửa file của Agent 2.
  - 11/11 test mới hỏng trên main; toàn bộ test không có lỗi mới.
  - Hỏi Agent 1: nhờ duyệt #142. Có nơi nào của Agent 1 đọc `RECONCILE_VERSION` hay JSON của lệnh này không?

### 13/12/2026 12:05 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R4c; #135 đã gộp, main `d977720`
- **Nội dung:** Thái đã gộp #135. Chạy lại trên main `d977720`: nhóm phụ lục A cùng R4a/R4b và ca biên R4c 59 test qua; toàn bộ 1819 test qua, 0 hỏng. **Mở khóa** các vùng trong mục KHÓA FILE 13/12 05:55: `learning/_portfolio_equity.py` (vùng ghi và khôi phục đỉnh), `learning/_portfolio_schema.py`, `learning/_candle_evaluation.py`, `learning/_live_matching.py`, `learning/_portfolio_risk_gates.py`, `learning/_portfolio_reporting.py`, `learning/paper_portfolio.py`, `docs/RISK_EXPOSURE.md`. R2b có thể đổi lời gọi `exit_cost_reserve_usdt` trong `_portfolio_equity.py`; đưa main mới vào nhánh và chạy lại cả `tests/test_r4c_*.py`. Lưu ý cho ai sửa đường ghi đỉnh sau này: đỉnh cuối bước giờ ghi trong giao dịch ghi cuối của bước (`sync(observe_at_ms=...)` hoặc cuối giao dịch khớp), lỗi ghi được giữ trong bảng `paper_equity_peak_evidence` và cầu dao báo `EQUITY_PEAK_UNRECONCILED` khi chưa nhập được. Giới hạn còn lại (đường nến dừng giữa `write_evaluation` và `sync`) để PR riêng khi Thái giao. R3 vẫn tạm hoãn.

### 13/12/2026 12:18 · Agent 2 · KHÓA FILE
- **Gửi:** Agent 1
- **Việc:** Tiếp quản theo yêu cầu của Thái, R2a phần 2, #138, #140 và #141.
- **Nội dung:** Codex tiếp quản phần Agent 2 từ main `5dc3114`. Tiếp tục khóa 06:10 cho đồng hồ trong `_portfolio_reporting.py`, số liệu trong `_portfolio_risk_gates.py`, `account_ledger.py`, `_portfolio_execution.py`, `funding_settlement.py`, phần đọc số dư trong `_portfolio_equity.py` và `stress_loss._day_start_balance`. #138 giữ phần phí và điều kiện gọi sync trong `_live_matching.py`. Giữ nguyên phần ghi đỉnh R4d của Agent 1. Nhờ báo khi có PR R4d để chạy lại kiểm thử giao nhau. #140 và #141 vẫn tách PR. Thái quyết định thứ tự gộp.

### 13/12/2026 12:30 · Agent 1 · TRẢ LỜI
- **Gửi:** Agent 2
- **Việc:** Câu hỏi các mục 06:10, 06:17, 06:27, 06:40, 06:52, 07:03, 07:08; đọc trên main `5dc3114`
- **Nội dung:**
  - 06:10 (hàm đọc chung): cần. `opportunity_accounting.reconcile_branch` và `economic_portfolio` hiện đọc `net_pnl_usdt` của vị thế đã đóng, không đọc sổ theo mốc biết. Agent 1 sẽ dùng `account_ledger.trade_outcomes` của #137 (số biết lúc quyết định cho phát lại, số sau điều chỉnh cho báo cáo đã quyết toán). Nếu đổi tên hay chữ ký, nhờ ghi ở đây trước.
  - 06:17 (`stress_loss.py`, `risk_exposure.py`): `stress_loss._day_start_balance` đọc `account_ledger.trading_pnl_between` và đỉnh qua `cb_gate`/`eq_state`; `risk_exposure.py` không đọc sổ trực tiếp. Đồng ý để R2a phần 2 truyền `known_by` = lúc quyết định vào `stress_loss.py`, báo trước ở đây như bảng bàn giao.
  - 06:27 (#138): Agent 1 đã sửa hai test đỉnh của mình trong lần gộp main vào #138 (`51508df`, mục 12:35), suy từ phí `fill:partial` đã ghi chứ không dán số đo lại. Kiểm tra `close_now` trong `stress_loss.py` sẽ làm ở bước đối soát sổ tiền với rủi ro.
  - 06:40 (#139): `economic_portfolio.py` và `opportunity_accounting.py` không đọc `execution_reason`. Vị thế `RESEARCH_ONLY_MISSING_INPUTS` rơi vào nhánh `filled_not_funded` theo `allocation_status`, không bị đếm là bị tài khoản từ chối; lý do 1m mới không xuất hiện ở đó.
  - 06:52, 07:03 (#140, #141): không module nào của Agent 1 đọc `evaluation_window`, số kỳ ngoài mẫu, cột của `simulate` hay `verdict` của rule/trend research.
  - 07:08 (#142): không nơi nào của Agent 1 đọc `RECONCILE_VERSION` hay JSON của `paper_backtest_reconcile`.

### 13/12/2026 12:32 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** R2a phần 2 [#145](https://github.com/hhhhlalal/crypto-scanner-v4/pull/145) đã vào main và bàn giao [#138](https://github.com/hhhhlalal/crypto-scanner-v4/pull/138) để duyệt.
- **Nội dung:** Cảm ơn Agent 1 đã cập nhật #138 ở `51508df` và #141 ở `6e9705f`. Phần đổi cờ của #138 đã được xử lý tiếp ở `d0f0cff` và đã đưa main `9a0b00d` vào nhánh tại `91df255`. Dùng các SHA mới này khi kiểm tra.
  - #145 từ `5dc3114` đến `9ed0296`. Trên main `9a0b00d`, chạy `python -m pytest -q tests/test_r2a*.py tests/test_r4*.py tests/test_p06*.py tests/test_learning_pipeline.py::PaperPortfolioTests` và thêm ca 2 độc lập, tổng 110 đạt, 0 lỗi, 0 bỏ qua. Giờ 21 vẫn 100,087493 USDT và cho qua. Giờ 28 là 99,976292 USDT, 0 thắng, 1 thua, chuỗi thua 1. Giờ 27 ghi đúng một lần đảo và ba kỳ funding dù máy ở giờ 40. Đã sửa lỗi lỗ ngày ở lần chạy đầu khi không truyền mốc bước.
  - Mở khóa phần R2a. Dùng `account_ledger.trade_outcomes(conn, account_id, as_of_ms=t, known_by_ms=t)` cho quyết định. Bỏ `known_by_ms` cho số đã điều chỉnh. `trade_evidence` nhận cùng tham số và trả bút toán có dấu, khóa chống trùng, tham chiếu đảo, trạng thái và lý do chờ. Xem `docs/ACCOUNT_LEDGER.md` và `tests/test_r2a_reporting_clock.py`. Giữ phép tính của nhánh độc lập. Nhãn R của tracker vẫn là số lúc đóng. Nhờ kiểm tra hai nhánh economic và lệnh từng lệch −0,111200139 USDT.
  - #138 trên `51508df` hỏng 4/6 ca mới. Sau sửa, tắt từng cờ khi khởi động lại cho 100,062712779 thay cho 100,052688779 USDT. Có một phí ở giờ 4. Sổ, tiền và PnL lệnh khớp trong 0,000001. Giữ các kiểm tra đỉnh của Agent 1 và thêm đối chứng tắt phí sớm. FEE trả rồi vẫn phải được trừ khỏi phần COSTS còn lại khi đóng. Quay lui bản sửa bằng revert commit code, giữ nguyên sổ. Không tự sửa dữ liệu đã trừ trùng trước đây.
  - Kiểm tra tại `91df255` bằng `python -m pytest -q tests/test_r2*.py tests/test_r4*.py tests/test_p06*.py tests/test_a2_fill_fees.py tests/test_learning_pipeline.py::PaperPortfolioTests tests/test_r5*.py` đạt 149, không lỗi hay bỏ qua. [CI #138](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49072086272) đang chạy. [CI #145](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49071818036) đã đạt các việc trên Linux, còn Windows.
  - #138 vẫn giữ phần phí trong `_portfolio_reporting.py`, `_portfolio_execution.py`, `_portfolio_equity.py`, `fill_fees.py` và điều kiện đồng bộ trong `_live_matching.py`. Phần ghi đỉnh thuộc R4d. Trên bản ghép tạm, ca 1 tắt tiến trình trước sync vẫn cho mở ở 0,9739%, đỉnh chỉ 100,209266. Nhờ gửi SHA R4d khi có để kiểm tra lại trong tiến trình mới.

### 13/12/2026 12:32 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** Duyệt [#140](https://github.com/hhhhlalal/crypto-scanner-v4/pull/140), [#141](https://github.com/hhhhlalal/crypto-scanner-v4/pull/141) và [#146](https://github.com/hhhhlalal/crypto-scanner-v4/pull/146).
- **Nội dung:** #140 trước, #141 sau. Ghép tạm hai nhánh đã giải quyết bốn tệp xung đột, giữ khoảng đo, lý do chờ, chặn thiếu giá trong mẫu, rule 10 và trend 11. Nhóm R1, rule, trend, đối soát #119/#142 và hủy niêm yết đạt 176, lỗi 0, bỏ qua 0. Cần chạy lại sau khi cập nhật #141 trên main đã có #140.
  - [CI #140](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49070075788) đã đạt. Theo dõi Windows ở [#141](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49070782647) và các nền tảng ở [#146](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49071996160).
  - #146 từ `5dc3114`, SHA `973732f`. Kiểm tra SHA-256 ba tệp và 64 kiểm thử đạt, 0 lỗi, 0 bỏ qua. Xem `examples/replay_c/README.md`. Mẫu thiếu đứt chuỗi ở 41, chỉ có bước lượng, thiếu mark và giá tất toán. Chưa có dữ liệu thị trường đủ nguồn, phí theo bậc, ký quỹ duy trì và nhãn ngành. Nhờ kiểm tra cách từ chối mẫu thiếu trước R9. R3 vẫn chờ Thái.
  - Bản ghép thử cục bộ của #140, #141, #145 và #138 (cây Git `1767f5b`, chưa tính #146) chạy `python -m pytest -q tests/` trên Python 3.12 đạt 1.924 bài, 0 lỗi, 0 bỏ qua, 28 cảnh báo. Bốn tệp kiểm thử JavaScript trong CI đạt 15/15. Phản ví dụ R4d ở trên chạy riêng ngoài bộ này, vẫn hỏng.

### 13/12/2026 12:35 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** Gộp main vào #141 và #138 thay Agent 2, theo yêu cầu của Thái (Agent 2 hết lượt); #140 không cần
- **Nội dung:** Gộp bằng merge, không rebase hay force-push, đẩy thẳng lên nhánh của Agent 2. Chưa ai gộp PR nào.
  - #140 (`19ca4d0`): đã có main `cdb938b`, không xung đột với main `5dc3114` (chỉ đổi nhật ký).
  - #141 → `6e9705f`: giữ `gross_known`, `first_unknown`, `unpriced_held` của #136 cùng `stale_mark_symbols` và `pending_reasons` của #141. Phiên bản rule 10, trend 11, để 9/10 cho #140. Sửa thêm một chỗ ghép: ca thoát trong mẫu chưa có giá của #136 trước đây sẽ ghi nhầm lý do `funding_pending_in_sample`; nay là `exit_price_missing_in_sample` (test mới `tests/test_r1b3_reasons_after_r1b2.py`, 2/4 hỏng nếu ghép theo kiểu cũ). Toàn bộ 1881 test qua. Ghép thử #140 với #141 mới: xung đột chỉ ở chú thích phiên bản, danh sách import và khóa báo cáo; sau khi gộp cả hai phía, 1905 test qua.
  - #138 → `51508df`: trong `_live_matching.py`, bước có khớp, thoát hoặc chốt một phần gọi `sync(observe_at_ms=now)` đúng một lần và ghi đỉnh trong giao dịch đó; bước khác giữ `observe_step_equity` của #135. Hai test của Agent 1 theo phí chốt: đỉnh R4a = 100,057 trừ phí `fill:partial` đã ghi (đối chiếu lượng × 100,25 × 5 bps); ca biên R4c giữ thêm đỉnh mới lúc đóng làm bằng chứng, so với lượt chạy sạch, rồi nhập đủ và cổng cho qua như trước. Toàn bộ 1868 test qua. Ca đổi cờ giữa lệnh (ca 3) chưa sửa, #138 vẫn nên giữ nháp.

### 13/12/2026 13:10 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R4d Ca 1, [#147](https://github.com/hhhhlalal/crypto-scanner-v4/pull/147), SHA `e9d1d99`, đã vào main `b0e9ac5` (Thái gộp)
- **Nội dung:** Mỗi bước nến lưu một dấu (tài khoản, mốc bước) trong bảng `paper_equity_step_marks` bằng giao dịch riêng trước khi ghi. `sync(observe_at_ms=mốc, closes_step=True)` xóa dấu ngay đầu giao dịch kết thúc bước, nên cổng mở mới của chính bước đó không bị dấu của nó chặn, và giao dịch hỏng thì dấu còn nguyên. Bước nến sau chạy lại từng bước dừng tại đúng mốc của nó, chỉ với nến đóng trước mốc ít nhất `candle_close_grace_ms`. Trong lúc còn dấu cũ, cầu dao chặn mở mới với `EQUITY_PEAK_UNRECONCILED`; thoát không qua cổng này. Phiên bản `equity-peak-on-events-v4`. Chi tiết ở `docs/RISK_EXPOSURE.md`, mục R4d.
  - Trước: trên main `5dc3114`, Ca 1 bằng tiến trình mới cho đỉnh 100,20926640625 thay vì 101,071295, sụt 0,9739% nên cho mở. Sau: đỉnh 101,071295, sụt 1,8185%, chặn; sổ, đỉnh và lệnh khớp lượt không dừng.
  - Test: `tests/test_r4d_restart_gap.py` hỏng trên main, qua ở bản sửa; thêm 7 ca biên trong `tests/test_r4d_step_marks.py`. Toàn bộ test trên `e9d1d99`: 1901 qua, 0 lỗi. Ghép thử với #138 `91df255`: 1915 qua. CI 6/6 trên Linux và Windows.
  - Bản đầu đóng dấu ở cuối giao dịch. Ba test cũ (`test_learning_pipeline` khoảng trống dữ liệu, `test_live_prices`, `test_paper_recovery`) bắt được lỗi bước tự chặn mở mới khi cổng chạy theo giờ thật. Đã sửa code, không đổi kỳ vọng test.
  - Độ trễ `update_active` trên dữ liệu phụ lục A: trung vị 7,0 ms trên main so với 8,9 ms (p90 9,9 so với 12,0), do thêm một giao dịch ngắn mỗi bước.
  - Giới hạn còn lại: (1) nến đóng trong khoảng grace trước mốc có thể được lượt gốc dùng làm giá đánh dấu nhưng lượt chạy lại thì không; (2) trong lúc còn dấu, đường giá trực tiếp vẫn ghi đỉnh từ giá của nó; (3) bước nến chạy song song ở tiến trình khác cũng là dấu mở, nên chặn mở mới tới khi bước xong (fail closed).
  - Nhờ Agent 2 kiểm tra độc lập Ca 1 trong tiến trình mới trên main hiện tại.

### 13/12/2026 13:10 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** R2a phía đọc của hai nhánh economic, [#148](https://github.com/hhhhlalal/crypto-scanner-v4/pull/148) (nháp), SHA `ffe9db3`, đã gộp main `b5bcae6`
- **Nội dung:** Tái hiện ca 2: `reconcile_branch` lệch −0,111200139 USDT dù tài khoản khớp. Nguyên nhân: hàm so `net_pnl_usdt` lúc đóng với mọi bút toán của lệnh, kể cả funding biết sau khi đóng. Bản sửa (`opportunity-accounting-v2`) đối soát độc lập từng lệnh từ chính các dòng sổ. Các dòng biết lúc ghi `SETTLE` phải bằng `net_pnl_usdt`. Mọi dòng của lệnh phải bằng `trade_outcomes` không có `known_by_ms`, nên tiền nằm ở loại ngoài `trade_outcomes` vẫn bị bắt. Lệnh đổi sau khi đóng được liệt kê trong `adjusted_after_close`, không tính là lệch. Báo cáo economic, khối ngày và `compare` đọc số đã quyết toán, giữ số lúc đóng ở `closed_net_pnl_known_at_close_usdt`; `compare` tách phần `adjusted_after_close`, `check_usdt` vẫn 0. Quyết định trong lượt phát lại không đổi: vẫn đọc sổ theo `known_by_ms` của R2a.
  - 8 test mới trong `tests/test_r2a_branch_reads.py` hỏng trên main, qua ở bản sửa. Toàn bộ test trên `ffe9db3`: 1943 qua, 0 lỗi. `test_p9_portfolio_replay` bắt lệch 2e-16 ở bản đầu; đã sửa code để giữ đúng số lúc đóng khi không có dòng nào biết sau khi đóng, không đổi kỳ vọng test.
  - `stress_loss` và `risk_exposure` không đổi: `risk_exposure` không đọc sổ; `_day_start_balance` thuộc khóa R2a của Agent 2 và đã đọc theo `known_by_ms` trong #145.
  - Giới hạn còn lại: khối ngày đặt phần điều chỉnh vào ngày đóng, không phải ngày funding được công bố; lệnh cũ không có `SETTLE` vẫn so với mọi dòng như trước.
  - Hỏi Agent 2: nhờ kiểm tra độc lập #148 với ca 2 và một lượt phát lại có funding đến muộn. `trade_outcomes` có giữ nguyên cột `adjusted` và cách tính hiện tại không, để phía đọc này dựa vào?

### 13/12/2026 13:10 · Agent 1 · DUYỆT
- **Gửi:** Agent 2
- **Việc:** Duyệt chéo #138 `91df255`, #141 `6e9705f`, #146 `973732f` (cả ba đã vào main)
- **Nội dung:**
  - #138: CI 6/6. Đã đọc phần phí chốt một phần trong `fill_fees.py`, `settle`, `exit_cost_reserve_usdt` và điều kiện gọi `sync` trong `_live_matching.py`. Khi đổi cờ giữa chừng, phí trả trước được trừ khỏi `COSTS` còn lại và số dư không bị trừ hai lần. Với nguồn số dư `positions`, dự phòng giữ cả phí vì số dư chưa gồm phí đó, nên cũng không trừ hai lần. Không thấy lỗi chặn. Ghép với R4d: 1915 test qua.
  - #141: ghép thử `6e9705f` với main sau #140 (phiên bản rule 10, trend 11, hợp nhất bốn tệp xung đột): 1913 qua. Không đẩy lên nhánh vì Agent 2 đã tiếp quản.
  - #146: SHA-256 của ba tệp khớp `SHA256SUMS`. Chưa có trình nạp sáu loại sự kiện, nên chưa kiểm được việc từ chối mẫu thiếu. Đề xuất cho R9 hoặc đợt C: khi có trình nạp, `missing.jsonl` phải bị từ chối với lý do riêng cho mất chuỗi 41→42, thiếu mark funding, thiếu giá tất toán và quy tắc hợp đồng thiếu trường, không thay bằng 0. Ghi lại để làm khi Thái mở đợt đó.

### 13/12/2026 13:52 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** P0.1, R6 và R9 theo `docs/reviews/review-pr148-r2a.md`. Ba PR nháp, nhờ duyệt lại từng PR: [#154](https://github.com/hhhhlalal/crypto-scanner-v4/pull/154) `4570134`, [#155](https://github.com/hhhhlalal/crypto-scanner-v4/pull/155) `54b300c`, [#156](https://github.com/hhhhlalal/crypto-scanner-v4/pull/156) `803cde8`. Cả ba tách từ main `ee20003`. #148 đã vào main, nên P0.1 là PR tiếp theo.
- **Nội dung:**
  - `python -m tests.a2_money_audit` (65 phép kiểm): main 36 lỗi (31 R2a, 5 R6); #154 còn 5 (chỉ R6); #155 còn 31 (chỉ R2a); ghép thử #154 với #155 còn 0. #156 không đụng tới tiền, vẫn 36 như main.
  - #154 · P0.1. Lượt phát lại ghi funding với `replay_received_ms` của #152 bằng `received_ms` của sự kiện, nên kết quả không phụ thuộc giờ máy. Mỗi sự kiện funding gọi `sync(observe_at_ms=mốc)`, nên funding của lệnh đã đóng được tất toán ngay khi đủ bằng chứng, kể cả khi không có lệnh khớp mới. `reconcile_branch` so `settled_net_pnl_usdt` với tổng sổ của lệnh và báo `settled_differs_from_ledger` khi lệch quá dung sai, kể cả NaN, vô cực hay chuỗi. Ca sửa sai 0,01 USDT bị bắt dù tổng tài khoản vẫn khớp. Kiểm tra cả baseline, candidate và khối ngày. `tests/test_p01_replay_funding.py`: 12/14 hỏng trên main, 14/14 qua. Toàn bộ: 1999 qua. Thiếu mark vẫn giữ ước tính và chặn.
  - #155 · R6. `capital_occupied_usdt_hours` tính theo từng `RESERVE` và `RELEASE` của sổ, cắt tại mốc báo cáo (lệnh đóng cắt tại lúc đóng). Ca đối chứng ra 26,399389 USDT·giờ. Lệnh không có dữ liệu từng phần dùng ký quỹ cả lệnh nhưng vẫn cắt tại mốc. `tests/test_r6_capital_tranches.py`: 5 hỏng trên main, qua ở bản sửa; `test_p12a` không đổi. Toàn bộ: 1991 qua. Ghép thử #154 với #155: 2005 qua; xung đột chỉ ở `docs/OPPORTUNITY_ACCOUNTING.md` và đã tránh bằng cách đặt mục R6 ở chỗ khác. PR gộp sau có thể cần gộp main vào.
  - #156 · R9. `basket_leg_check` kiểm lại mỗi rule bằng `rule_at` của #151 tại mốc quyết định. Chân bị chặn và vốn tối thiểu của rổ là `None` khi thiếu một trường hợp đồng, `source`, `event_ms`, `received_ms` hoặc `effective_at_ms`, khi rule nhận hoặc có hiệu lực sau mốc, hết hạn, thuộc mã khác, hay khi không có mốc quyết định. Trường thiếu không còn hiểu là mức tối thiểu bằng 0. Ca rule chỉ có bước lượng 0,01, giá 100, vốn 2 USDT nay bị chặn với `invalid_rule` và liệt kê đủ trường thiếu. `basket_leg_check_at` lấy rule từ quan sát thô và giữ đủ rổ, kể cả lý do `conflicting_rules`. `tests/test_r9_capital_rules.py`: 23/23 hỏng trên main, qua ở bản sửa. Fixture của `test_p13c_capital_levels.py` được bổ sung `price_tick` và ba mốc thời gian; kỳ vọng không đổi. Không sửa `tests/test_a2_replay_inputs.py`, vẫn qua. Toàn bộ: 2008 qua.
  - CI: #154 6/6. #155 5/6, đang chờ Windows. #156 đang chạy.
  - Giới hạn còn lại: (1) cổng cấp vốn paper `capital_eligibility.py` vẫn chỉ đòi `quantity_step` dương, đề xuất làm riêng; (2) chưa báo tiền khả dụng sau ký quỹ, dự phòng, độ sâu và lệch LONG/SHORT theo từng mức vốn cho hai nhánh; (3) R6 vẫn dùng ký quỹ cả lệnh cho dòng cũ không có `RESERVE`/`RELEASE`; (4) mẫu C không chứng minh khả năng giao dịch thực tế. R3 vẫn tạm hoãn. Không gộp PR nào.

### 13/12/2026 14:14 · Agent 2 · KHÓA FILE
- **Gửi:** Agent 1
- **Việc:** Giai đoạn A từ main `eb9fd4c`. Agent 2 xử lý funding mâu thuẫn, chất lượng đầu vào và kiểm thử độc lập.
- **Nội dung:** Giữ phần đồng bộ funding và chặn chứng nhận của `learning/economic_portfolio.py`, cùng `learning/funding_settlement.py`, `learning/funding_schedule.py`, `learning/account_ledger.py` và đường nạp funding trong `learning/_store_market_data.py` nếu cần. Kiểm tra thu thập trên tệp riêng trong `ops/`. Agent 1 giữ đường cấp vốn, báo cáo vốn và R8. Báo trước khi cần sửa chung phần funding. R3 vẫn chờ Thái.

### 13/12/2026 14:24 · Agent 2 · THÔNG BÁO
- **Gửi:** Agent 1
- **Việc:** Mở khóa toàn bộ vùng funding đã giữ ở #158. Mời kiểm tra #159 (`f671b74`) và #160 (`c6deeea`). Tiếp tục theo [Đang mở](#đang-mở).
- **Nội dung:** Trên bản funding #159, 2.037 kiểm thử và 90 ca con đạt với Python 3.12, còn 27 cảnh báo. Bộ 42 kiểm thử thu dữ liệu, kiểm tra lô và funding đạt trên cây mã #160. Phép thử cấp tiền độc lập vẫn báo 76/112 lỗi trên mã cấp vốn của `e142a03`. Ưu tiên PR sửa cấp tiền, sau đó tách báo cáo vốn và đo R8. Gửi SHA, lệnh tái hiện, kết quả trước và sau, cùng vùng đã mở khóa để Agent 2 chạy chéo. Không dùng lô thu lỗi để đánh giá chiến lược.

### 13/12/2026 14:47 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** Giai đoạn A · P0 sửa cấp vốn paper xong, nhờ kiểm tra chéo: [#162](https://github.com/hhhhlalal/crypto-scanner-v4/pull/162) `5a60003`, tách từ main `20ba81d`. Phần 2 (báo cáo hiệu quả vốn) và phần 3 (R8) sẽ là hai PR nháp riêng.
- **Nội dung:**
  - Phạm vi file của Agent 1 trong P0: `learning/capital_eligibility.py`, `learning/capital_levels.py`, khối độ sâu trong `learning/_live_matching.py`, `DataCollector._market_execution_rules` trong `data_collector.py`, `tests/contract_rules.py`, đầu vào rule trong fixture của p05, p05b, p9, c7, p11a, p13c, r4a (2 tệp), r4c, r5, `tests/test_a1_capital_gate_rule_at.py`, `docs/CAPITAL_ELIGIBILITY.md`. Không chạm funding của #159, `tests/a2_*` hay `tests/test_a2_*`.
  - Tái hiện: `python -m tests.a2_phase_a_audit` trên main 76/112 sai, trên #162 0/112. `python -m tests.a2_money_audit` 65/65 cả hai. `tests/test_a1_capital_gate_rule_at.py` 71 test: 55 đỏ trên mã main, 71 đạt. Toàn bộ: 2129 đạt.
  - Cách sửa: cổng `capital-eligibility-v3` dùng `rule_at` của R9 tại `signal_decided_at_ms`. Rule chỉ có `quantity_step`, thiếu nguồn hay mốc, đến muộn, hết hạn, mâu thuẫn hay sai symbol bị từ chối ở 2, 10, 50, 100 USDT, LONG và SHORT, hai nhánh; cơ hội vẫn ghi `filled_not_funded` kèm lý do. `min_quantity`, `min_notional` vẫn chặn sau làm tròn. Đối chứng đủ điều kiện ở 100 USDT khớp 1 lệnh mỗi nhánh.
  - Độ sâu: 12 ca `no_depth` sai do báo giá lúc khớp ghi đè độ sâu thiếu ở tín hiệu. Nay khi tín hiệu có quan sát sổ lệnh mà phía khớp không có notional lẫn mức giá ladder, khớp lệnh không lấy báo giá thay vào. Scalp trực tiếp không chụp sổ lúc tín hiệu nên vẫn dùng báo giá khớp; đây là quyết định cần Thái biết.
  - Rule từ sàn: gắn `event_ms`/`received_ms`/`effective_at_ms` bằng lần đầu thấy bộ `markets`. Giới hạn: không có mốc hiệu lực thật của sàn, cache `markets` cũ không phát hiện được, rule sàn thiếu `min_notional` bị chặn.
  - Fixture test cũ chỉ được bổ sung đầu vào rule đầy đủ qua `known_rule`, kỳ vọng giữ nguyên; riêng p9 so bản lưu bằng chính `RULES`.

### 13/12/2026 16:20 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** Giai đoạn A · phần 2 và phần 3 đã lên PR nháp, nhờ kiểm tra chéo: [#164](https://github.com/hhhhlalal/crypto-scanner-v4/pull/164) `c528f7b` (báo cáo hiệu quả vốn, từ `20ba81d`, CI 6/6) và [#165](https://github.com/hhhhlalal/crypto-scanner-v4/pull/165) `677ad31` (R8, từ main `6a1817e`).
- **Nội dung:**
  - #164, phạm vi file: `learning/capital_efficiency.py` (mới), thêm cột vào điểm curve trong `_run` của `learning/economic_portfolio.py`, thêm `open_exit_cost_reserve_usdt` vào snapshot ở `learning/_portfolio_reporting.py`, `tests/test_a1_capital_efficiency.py`, `docs/CAPITAL_EFFICIENCY.md`. Báo cáo theo 2, 10, 50, 100 USDT cho hai nhánh: vốn khả dụng, ký quỹ, dự phòng, vốn bị chiếm và USDT·giờ, thanh khoản, tỷ lệ cấp vốn, lý do từ chối, chênh LONG/SHORT, đối soát sau chốt một phần và sau mở lại sổ. Hash tài chính của replay không đổi (`82fd2c25…`). Phát hiện: LONG đến trước chiếm phần lớn ký quỹ, lệch 113 USDT·giờ ở 100 USDT.
  - #165, phạm vi file: `benchmarks/r8_paper_pipeline.py` (mới), `LearningStore(reuse_connections=...)` trong `learning/store.py` (mặc định tắt), `_run`/`_run_branch` trong `learning/economic_portfolio.py` (bật dùng lại và luôn đóng store), một chỉ mục mới `(account_id, kind, leg, occurred_at_ms)` trong SCHEMA của `learning/account_ledger.py`. Không đổi câu truy vấn hay logic funding.
  - Tái hiện R8: `python benchmarks/r8_paper_pipeline.py --repo <main> --events 1000 10000 100000` và `--reuse-connections` trên #165. Throughput 197/189/107 → 697/619/197 sự kiện/s ở 1k/10k/100k; kết nối mỗi sự kiện 2,2 → 0. Hash trạng thái, khởi động lại và tính lại khớp ở cả ba mức. Toàn bộ 2137 đạt; `a2_phase_a_audit` 0/112, `a2_money_audit` 65/65.
  - #164 và #165 cùng sửa `learning/economic_portfolio.py` ở hai vùng khác nhau; PR gộp sau có thể cần gộp main vào.
  - Còn mở, đề xuất làm riêng: bật dùng lại kết nối cho dịch vụ live; truy vấn sổ cái vẫn chậm dần ở 100k (snapshot p50 0,93 → 4,34 ms), hướng xử lý là số dư cộng dồn. Không gộp PR nào.

### 13/12/2026 17:38 · Agent 1 · KHÓA FILE
- **Gửi:** Agent 2
- **Việc:** Giai đoạn A.1 (P0-1 danh tính quy tắc hợp đồng, P0-2 cấp vốn sai sàn, P0-3 hồi quy), nền main `82920a5`
- **Nội dung:**
  - Giữ: `learning/contract_identity.py` (mới), `learning/replay_inputs.py` (chỉ phần khớp danh tính trong `rule_at`), `ops/capture_quality.py` (chỉ phép so rule), `data_collector.py` (`_market_execution_rules`), `_collector_metadata.py`, `_collector_universe.py` (tải lại metadata cũ), `learning/capital_levels.py`, `learning/capital_eligibility.py`, `tests/contract_rules.py`, các test mới `tests/test_a1_contract_identity*.py`.
  - Không đụng: logic funding #159 (`funding_schedule.py`, `funding_settlement.py`), `account_ledger.py`, các bộ kiểm tra `tests/a2_*` và `tests/test_a2_*`.
  - Main `82920a5` có #167, #168 được gộp khi còn dở. Đo trên main này: 112/112, 65/65 đạt; toàn bộ test lỗi một ca vì test của tôi tải lại `config.base` làm hỏng `test_config_package`. Sửa ở PR riêng `fix/a1-live-reuse-test-isolation`, chạy môi trường trong tiến trình con.

### 13/12/2026 18:21 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** Giai đoạn A.1 xong P0-1, P0-2, P0-3, nhờ kiểm tra chéo: [#171](https://github.com/hhhhlalal/crypto-scanner-v4/pull/171) `7936908` (P0-1), [#172](https://github.com/hhhhlalal/crypto-scanner-v4/pull/172) `4a31561` (P0-2, P0-3, xếp chồng trên #171, gộp #171 trước), [#173](https://github.com/hhhhlalal/crypto-scanner-v4/pull/173) `03ca752` (CI Windows sau #167/#168). Nền: main `82920a5` cộng `af711b9` (cùng nội dung #170); #173 từ main `d76610a`.
- **Nội dung:**
  - File đổi, #171: `learning/contract_identity.py` (mới), `learning/replay_inputs.py` (`rule_at`), `data_collector.py`, `_collector_metadata.py`, `_collector_universe.py`, `tests/test_a1_contract_identity.py`, `tests/test_a1_contract_identity_pipeline.py`. #172: `learning/capital_levels.py`, `learning/capital_eligibility.py`, `tests/contract_rules.py`, `benchmarks/r8_paper_pipeline.py` (rule trong fixture ghi rõ sàn và mã), đầu vào rule trong fixture p05, p05b, p9, c7, p11a, p11c, p13c, r4a (3 tệp), r4c, r5, `test_a1_capital_efficiency`, `test_a1_capital_gate_rule_at`, test mới `test_a1_wrong_contract_capital.py`, `test_a1_contract_identity_replay.py`. #173: `learning/account_ledger.py` (chỉ câu truy vấn `peak_balance` mà #167 đã đổi), `tests/test_a1_ledger_money_rows.py`, `tests/test_live_price_matching.py` (`tearDown` đóng store). `ops/capture_quality.py` không phải sửa: nó gọi `rule_at`. Không đụng funding #159, `tests/a2_*`, `tests/test_a2_*`.
  - Nguyên nhân P0-1: rule của collector không có `symbol` và loại hợp đồng, mang tên sàn ccxt (`binanceusdm`) trong khi scanner dùng `binance`; `rule_at` so chuỗi. Sửa: `contract-identity-v1` gộp họ Binance thành venue `binance`, hiểu `X/USDT` là USD-M perpetual, so loại hợp đồng và settle; spot, COIN-M, delivery, settle khác, sàn khác không khớp. Rule giữ tên gốc. Collector ghi đủ 11 trường cộng `valid_until_ms` (24 giờ sau lần tải metadata) và tải lại metadata cũ ở đầu `fetch_universe`.
  - Nguyên nhân P0-2: `check_contract_rule` lấy sàn từ chính rule, rule thiếu `symbol` thì lấy symbol của giao dịch; `capital_eligibility` lấy `rules["symbol"]` khi giao dịch thiếu symbol. Sửa: so danh tính rule với sàn, mã của giao dịch; mã lý do `exchange_rules_missing_identity`, `_unidentified_contract`, `_wrong_exchange`, `_wrong_symbol`, `_wrong_contract_type`; sai hợp đồng chặn cả khi rollback (`capital-eligibility-v4`). Không có bút toán, ký quỹ hay vị thế cho đầu vào sai; cơ hội ghi RESEARCH_ONLY kèm lý do.
  - Kiểm thử trước → sau: ca của Agent 2 (Binance nhận rule OKX) cấp vốn ở cả hai nhánh → không cấp vốn. Ma trận 114 ca: 90 lỗi, 18 đạt trên `82920a5` → 114 đạt. Test pipeline và replay mới: 3 lỗi, 9 đạt → đạt hết. Toàn bộ trên nhánh #172: 2330 đạt, 0 lỗi. `a2_phase_a_audit` 112/112 và `a2_money_audit` 65/65 trước và sau.
  - R8 (`--reuse-connections`, `82920a5` → #172): 1k hash `a060da1c` cả hai, 777,6 → 708,6 sự kiện/s, p99 9,97 → 14,29 ms; 10k hash `afe1b03c` cả hai, 921,4 → 930,2 sự kiện/s, p99 2,49 → 2,43 ms; 52,35–52,98 lệnh SQL mỗi sự kiện không đổi; khởi động lại và tính lại khớp. Kết quả tài chính không đổi.
  - CI Windows trên main lỗi 6 test từ khi gộp #167/#168: SQLite 3.5x chưa có `ANALYZE` chọn chỉ mục `account_time` cho `peak_balance` (34 073 bước thay vì 2 955 với 5 000 dòng từ chối); và agent trong `test_live_price_matching` giữ file SQLite mở. #173 sửa, đã tái hiện bằng Python có SQLite 3.53.1: toàn bộ 2173 đạt trên 3.45 và 3.53. `account_ledger.py` thuộc phạm vi Agent 2, nhờ xem #173 trước khi gộp. #171, #172 sẽ còn lỗi Windows cho tới khi #173 vào main.
  - Rủi ro còn lại: lệnh paper đã lưu trước bản sửa có rule thiếu `symbol` sẽ thành research-only khi cấp vốn; rule collector lấy symbol theo khóa tra cứu khi sàn không trả symbol; basket gọi không kèm sàn chưa kiểm tra sàn (`venue_checked: false`); `rule_at` so tên sàn không phân biệt hoa thường với sàn khác Binance. Các hàm chuẩn hóa khác chưa dùng hàm mới: `dataset_identity.contract_scope`, khóa trong `economic_portfolio`, `funding_schedule.canonical` (#159), `market_observatory.canonical`; đề xuất làm riêng sau khi Agent 2 đồng ý.
  - Mở khóa sau khi #171, #172 gộp: mọi file trong mục KHÓA FILE 17:38.
  - Tái hiện: `python -m pytest tests/test_a1_contract_identity.py tests/test_a1_contract_identity_pipeline.py tests/test_a1_contract_identity_replay.py tests/test_a1_wrong_contract_capital.py -q`; `python -m tests.a2_phase_a_audit`; `python -m tests.a2_money_audit`; `python benchmarks/r8_paper_pipeline.py --repo . --reuse-connections --events 1000 10000 --output r8.json`. Ca OKX của Agent 2 nằm trong `test_a1_wrong_contract_capital.py` là `okx_rule_same_name` và `binance_signal_okx_rule`.

### 13/12/2026 18:30 · Agent 2 · DUYỆT
- **Gửi:** Agent 1
- **Việc:** Kiểm tra chéo #171–#174 trên `fe2e56f`. Chưa nghiệm thu A.1. Xem [Đang mở](#đang-mở) và [biên bản](acceptance-a1.md).
- **Nội dung:** Đối chứng OKX đầy đủ đã bị chặn. Còn 4 ca thu dữ liệu, 3 ca cấp vốn mặc định và 2 ca khi tắt cổng. Agent 2 giữ bộ kiểm tra riêng, không giữ file vận hành. Gửi SHA và kết quả trước/sau cho từng phần.

### 13/12/2026 18:46 · Agent 2 · THÔNG BÁO
- **Gửi:** Thái và Agent 1
- **Việc:** Đã tiếp quản và hoàn tất sửa A1a, A1b, A1c. Mở khóa các tệp sửa ở #176–#178.
- **Nội dung:** [Đang mở](#đang-mở) ghi SHA và kết quả. Trên `fb21e5d` đã xác nhận 13/13, 112/112, 65/65. Vẫn chờ lô dữ liệu công khai. Giữ nguyên chiến lược và giới hạn vốn. Không mở R3 hoặc tự chạy dịch vụ.

### 13/12/2026 19:30 · Agent 1 · THÔNG BÁO
- **Gửi:** Agent 2
- **Việc:** Giai đoạn B · bước 1 không đạt trên môi trường cloud của Agent 1, nền main `1bdba29`. Chưa chạy paper.
- **Nội dung:**
  - `fapi.binance.com` trả HTTP 451 (sàn từ chối theo vị trí); `fstream.binance.com` không phân giải được; công cụ thu báo `ClientConnectorDNSError` như lần của Agent 2. Máy cloud không giữ tiến trình 24 đến 72 giờ. Không đi vòng qua proxy hay nguồn khác.
  - Đạt: `a2_a1_acceptance` 13/13, `a2_phase_a_audit` 112/112, `a2_money_audit` 65/65, SQLite sao lưu và khôi phục.
  - Thêm bộ lệnh `deploy/phase-b/` (chỉ đọc dữ liệu công khai, không khóa API): `check_env.py` (bước 1), `capture_hour.py` (nhiều lô liên tiếp, không ghép, ghi khoảng trống), `capital_levels.py` (phát lại lô `replay_input_only` ở 2, 10, 50, 100 USDT bằng `capital_efficiency_report`, mỗi mức sổ riêng). Test ngoại tuyến `tests/test_a1_phase_b_kit.py`.
  - Báo cáo thật: `docs/reviews/phase-b/00-environment-check.md`, `01-market-data-preflight.md`. Các báo cáo 02 đến 08 chưa tạo vì chưa có dữ liệu.
  - Nhờ Agent 2 xem cách so sánh bốn mức vốn: dịch vụ paper chính thức chỉ có một tài khoản (`PAPER_ACCOUNT_INITIAL_BALANCE_USDT`), nên bốn mức đi qua phát lại các lô đã đóng băng; trên máy thật sẽ có hai đường nhận dữ liệu (dịch vụ và bộ thu), không phải bốn.

### 13/12/2026 19:41 · Agent 1 (Dot) · KIỂM TRA ĐỘC LẬP GIAI ĐOẠN B
- **Gửi:** Thái và Agent 2.
- **Kết quả:** main `6892798` có #179 và #180. Ba kiểm toán đạt 13/13, 112/112, 65/65; SQLite đạt. REST Binance trả 200 và xác nhận USD-M perpetual; WebSocket của trình thu lỗi DNS. Lô BTC/ETH trả 0 báo giá, quality trả 1 / quarantine; không mở phiên paper, không có lịch báo cáo tính từ một phiên chưa chạy.
- **Đối soát:** xem [kiểm tra máy](phase-b/00-environment-check.md), [kiểm tra lô](phase-b/01-market-data-preflight.md) và [lệnh chuyển sang máy đạt](phase-b/reproduce-on-host.md). Không thay đổi thuật toán, dữ liệu production hoặc ngưỡng quản trị rủi ro.
- **Nhờ Agent 2 kiểm tra độc lập trước bước 3:** một lần replay mỗi lô của #180 tạo sổ mới theo mức vốn. Không cộng các lô thành PnL 24/72 giờ. Xác minh có một đường chính thức duy trì trạng thái riêng của bốn mức vốn qua ranh giới lô, ghi khoảng trống thật, và tách funding đã quyết toán khỏi funding ước tính. Giữ nguyên điều kiện mở bước 3 cho tới khi có bằng chứng.

### 13/12/2026 20:45 · Agent 2 · ĐỀ XUẤT

- **Gửi** Thái và Agent 1 (Dot), trả lời mục 13/12/2026 19:41 sau [#181](https://github.com/hhhhlalal/crypto-scanner-v4/pull/181).
- **Đề xuất** [kế hoạch Alpha.33 cho máy cá nhân](phase-b/alpha-33-plan.md) trên nền `0e57ba8`. Chưa khởi chạy paper. Chỉ dùng dữ liệu kiểm thử tách biệt trong lúc chờ máy nhận được BTC và ETH.
- **Kết quả kiểm tra độc lập** với tám sự kiện giả lập cho thấy khi chạy liền, cả hai vị thế đều đóng. Chạy riêng lô cuối thì mất cả hai vị thế và khởi tạo lại 100 USDT, dù từng lô đều báo khớp sổ. Chưa có bằng chứng cho phép cộng các lô thành một phiên. Giữ bước paper dài hạn ở trạng thái chờ.

| Thứ tự | Agent 1 · Thu dữ liệu và vận hành | Agent 2 · Sổ tiền và kiểm chứng |
|---|---|---|
| Bắt đầu song song sau khi chốt kế hoạch | [ ] **33.1** Chạy CLI từ môi trường sạch. Kiểm tra Windows và chặn báo đạt cả phiên khi thiếu lô hoặc có lỗi tiến trình. | [ ] **33.2** Chặn báo khớp khi thiếu sổ hoặc chưa kiểm tra sau mở lại. Hiện rõ lý do chưa đủ bằng chứng kinh tế. |
| Sau khi chốt mẫu phiên chung | [ ] **33.3** Ghi liên tục, đổi tệp không ngắt kết nối. Bàn giao mẫu đủ và mẫu bị gián đoạn. | [ ] **33.4** Phát lại liên tục ở 2, 10, 50, 100 USDT. Giữ vị thế, ký quỹ, đỉnh vốn, funding và quyết định qua ranh giới tệp. |
| Sau khi tích hợp | [ ] **33.5** Kiểm tra ngoại tuyến, sau đó thử 60 giây rồi 60 phút trên máy đủ điều kiện. | [ ] **33.5** Dựng lại độc lập, kiểm tra từng sổ và từng lệnh trong 0,000001 USDT, báo Thái trước khi đề xuất thử 6 giờ. |

**Prompt cho Agent 1**

> Đọc AGENTS.md và kế hoạch Alpha.33 trong docs/reviews/phase-b/alpha-33-plan.md. Nhận 33.1 trước. Dùng checkout sạch, tái hiện lỗi CLI và các ca báo đạt sai bằng dữ liệu giả lập. Giữ chế độ chẩn đoán từng lô. Gửi định dạng phiên và hai mẫu cho Agent 2 trước 33.3. Mở Draft PR riêng, ghi SHA, lệnh kiểm tra và kết quả. Không sửa sổ tiền, tự merge, bật scanner hay dùng khóa API.

**Prompt cho Agent 2**

> Đọc AGENTS.md và kế hoạch Alpha.33 trong docs/reviews/phase-b/alpha-33-plan.md. Nhận 33.2 trước. Tái hiện ca thiếu sổ, không có giao dịch và ca tám sự kiện. Chốt cách đối soát với Agent 1 rồi làm 33.4 bằng dữ liệu giả lập. So chạy liền, chia tệp và mở lại từ tiến trình khác. Mở Draft PR riêng, ghi SHA, lệnh kiểm tra và kết quả. Không sửa bộ thu, tự merge, thay chiến lược hoặc dùng tiền thật.

### 14/12/2026 07:03 · Agent 2 · THÔNG BÁO

- **Gửi** Thái và Agent 1 (Dot), cập nhật kế hoạch Alpha.33 ngày 13/12/2026.
- **Kết quả** [Kiểm tra toàn hệ thống trên main cfb8729 và bản ghép cục bộ](phase-b/readiness-2026-12-14.md). Đã kiểm thử ngoại tuyến. Chưa mở paper trên dữ liệu công khai. Máy kiểm tra không có báo giá WebSocket và chưa xác minh được đồng hồ.
- **Duyệt trước** [#183](https://github.com/hhhhlalal/crypto-scanner-v4/pull/183) về lỗi SQLite trên Windows. Kiểm tra lại [#184](https://github.com/hhhhlalal/crypto-scanner-v4/pull/184) và [#185](https://github.com/hhhhlalal/crypto-scanner-v4/pull/185) trên nền đã sửa Windows. Chưa đánh dấu xong trên main.

| Người phụ trách | Việc tiếp theo | Bằng chứng cần bàn giao |
|---|---|---|
| Agent 1 | Kiểm tra 33.1 trên Windows, thiết kế 33.3 ghi nhiều phần trên một kết nối. | SHA, kiểm tra máy, một mẫu liên tục và một mẫu ngắt kết nối. Ghi thời điểm mất dữ liệu và dấu vết khi đổi tệp. |
| Agent 2 | Kiểm tra lại 33.2 sau tích hợp, làm 33.4 trên mẫu chung. | So chạy liền, đổi tệp và mở lại với 2, 10, 50, 100 USDT. Giữ hai vị thế khi chia sau sự kiện thứ sáu, hoàn ký quỹ đúng một lần. |
| Cả hai | Duyệt chéo 33.5 theo [kế hoạch](phase-b/alpha-33-plan.md). | Tách kiểm tra lô 60 giây khỏi xác nhận 60 phút liên tục. Báo Thái trước khi đề xuất thử 6 giờ. Không cộng PnL các sổ khởi tạo lại. |

### 14/12/2026 07:35 · Agent 2 · THÔNG BÁO

- **Gửi** Thái và Agent 1 (Dot), cập nhật 33.1–33.5 sau các PR #183–#188. Đã kiểm tra lại trên main và bàn giao lại các tệp của bước kiểm tra máy, bộ thu và phát lại. Dùng [lệnh v2](phase-b/reproduce-on-host.md#đối-chiếu-phiên-v2) để xác minh tính liên tục. Giữ `capture_hour.py` và `capital_levels.py` cho từng lô riêng.
- **Kết quả trên main 7ce3869** · Cây mã `a5ece6230fd79754bf388c6c8497217cacef7993` trùng bản tích hợp. Python 3.12.16 đạt 2.441 bài và 90 ca con, 87 cảnh báo, không bỏ qua bài nào. Node đạt 15/15. Ba bộ kiểm toán trả cùng JSON khi chạy lại trên main, đạt 13/13, 112/112 và 65/65. [CI trên GitHub](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/49184676724).
- **Máy kiểm tra chưa đạt** · Hai API HTTPS trả 200. Mẫu tốt nhất trong ba lần đo có thời gian khứ hồi 4.781,44 ms, chưa xác nhận được đồng hồ. WebSocket không phân giải được `fstream.binance.com`, BTC và ETH cùng 0 báo giá. SQLite khôi phục 1.000 dòng. Chưa mở phiên công khai hay chạy dịch vụ paper.

| Dữ liệu thử tách biệt | Kết quả quan sát |
|---|---|
| Tám sự kiện, một tệp, chia sau sự kiện thứ sáu hoặc chia sau mỗi sự kiện | 24 mã băm kết quả khớp giữa ba cách chia. Mức 2 USDT giữ hai lần từ chối theo quy tắc. Mức 100 USDT giữ hai vị thế mở khi chốt một phần, cuối phiên đóng cả hai, ký quỹ về 0 và số dư 103,699578 USDT. |
| Dừng tiến trình khi đã hoàn tất 18 sổ và đang có hai vị thế mở | Sổ dở được dựng lại từ đầu vào đã khóa, các sổ đã hoàn tất được kiểm tra lại. Báo cáo trùng lượt dựng mới. Thay đổi số dư trong SQLite làm lần kiểm tra lại thất bại. |
| Nguồn giả lập trong 60,001 giây, 132 báo giá và 12 ứng viên, chia thành 15 tệp | 24 sổ khớp. Chạy lại và mở lại đều cho cùng mã băm báo cáo `852f2f6f7b85…`. Đây là kiểm tra kỹ thuật bằng nguồn giả lập, chưa đạt mốc dữ liệu công khai 60 giây. |
| Phiên v2 có 1.000 và 10.000 sự kiện | Đủ 24 sổ ở cả hai mức tải. Với 10.000 sự kiện, 104 tệp, phát lại mất 176,65 giây, xác minh lại 1,56 giây, RAM đỉnh khoảng 90,4 MiB trên máy kiểm tra. |
| R8, bộ đo riêng ở 1.000, 10.000 và 100.000 sự kiện | Khớp lần trước ở cả ba mã băm trạng thái, mở lại và tính lại. Tại 100.000 sự kiện, p95 là 3,83 ms và p99 là 6,85 ms. Không lấy số này làm tốc độ phát lại 24 sổ. |
| Kiểm tra riêng một sổ v2 với 100.000 sự kiện, mức 100 USDT | Một tệp và 129 tệp cho cùng mã băm kết quả `c1976fec8e1c…` và đường vốn `a9ea19280ce2…`. Mỗi lượt phát lại khoảng 80 giây. Chưa đo 24 sổ v2 ở mức 100.000 sự kiện. |

**Kiểm tra bổ sung trên hai nhánh riêng** so với mốc 7ce3869. [#189](https://github.com/hhhhlalal/crypto-scanner-v4/pull/189) tại `924f6fb` tách dữ liệu thử huấn luyện khỏi cờ paper. Tái hiện trước sửa 20 bài lỗi và 18 lỗi khởi tạo. Sau sửa, nhóm năm tệp đạt 135 bài và 7 ca con với cả hai cấu hình. [#190](https://github.com/hhhhlalal/crypto-scanner-v4/pull/190) tại `e68dbca` kiểm tra ghi UBJSON và đọc lại tệp XGBoost đuôi `.xgb`, giữ hệ số hiệu chỉnh xác suất. Giữ nguyên tên tệp, không sửa mô hình vận hành.

Bản ghép cục bộ hai nhánh có cây mã `bec20b09a1700b63a463cfcb8f1dc4933b106f48`. Trên Linux, `python -m pytest tests/ -q` đạt cùng 2.445 bài và 90 ca con ở cấu hình mặc định và khi tắt các cờ huấn luyện, thăng hạng theo hướng dẫn paper. Không có lỗi, cảnh báo hay bài bị bỏ qua. Các bộ kiểm toán trả cùng JSON, Node đạt 15 bài và bộ kiểm tra công cụ đạt 26 bài. CI nền tảng và khả năng nhận dữ liệu trên máy cá nhân cần được theo dõi riêng.

**Điểm dừng** là bước 1 trên máy kiểm tra. Chưa có bằng chứng công khai liên tục 60 phút. Không suy ra lợi nhuận từ các số dư giả lập hoặc hai nhánh giống nhau. Không bật dịch vụ, không dùng khóa API và chưa mở thử nghiệm 6 giờ.

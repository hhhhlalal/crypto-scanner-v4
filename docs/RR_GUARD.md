# R:R ròng tối thiểu (rr-guard-v1)

[Mục lục tài liệu](README.md) · [Phân loại mục tiêu](TARGET_FOCUS.md) · [Bộ tối ưu WAVE](WAVE_OPTIMIZER.md)

Kế hoạch lệnh ghi R:R 1.2 trở lên, nhưng lệnh thắng trên tài khoản paper thường chỉ đem về một phần nhỏ khoản lỗ khi dính SL. Tài liệu này giải thích vì sao, hệ thống đã đổi gì và cách đo lại trên dữ liệu của bạn.

## Vì sao R:R thực tế thấp hơn kế hoạch

Tài khoản paper tính khối lượng sao cho một lần dính SL mất đúng ngân sách rủi ro, gồm cả phí. Lệnh chạm TP nhận khoảng cách tới TP trừ phí. Vì vậy tỉ lệ giữa lệnh thắng và lệnh thua là:

```text
R:R ròng = (thưởng − phí) / (rủi ro + phí)
```

Trước rr-guard-v1, năm điều làm con số này thấp hơn R:R ghi trên kế hoạch:

| Nguyên nhân | Ảnh hưởng |
| --- | --- |
| Lệnh swing chốt 50% ở 0.8R rồi dời SL về giá vào khi đi được 1R | Lệnh chạm 1.1R rồi quay đầu chỉ đem về 0.4R; lệnh chạm TP 1.5R đem về 1.15R |
| Lệnh scalp chốt 50% ở TP1 rồi dời SL về giá vào | Lệnh chạm TP1 rồi quay đầu chỉ đem về 0.6R trước phí |
| Bộ lọc R:R không tính phí và trượt giá | Phí khứ hồi khoảng 0.14%; với SL scalp khoảng 0.2% giá, phí chiếm khoảng 0.7R |
| R:R đo tại tâm vùng entry | Nến xác nhận đóng ở nửa bất lợi của vùng, nên rủi ro thực lớn hơn và phần thưởng nhỏ hơn |
| Hạng A chỉ cần R:R thô 1.0 | Lỏng hơn hạng B (1.2) |

## Hệ thống làm gì bây giờ

1. **Một cổng cho mọi lệnh.** Setup hạng A, hạng B và tín hiệu scalp đều cần R:R ròng ít nhất `MIN_NET_RR` (mặc định 1.2) tại giá khớp xấu nhất trong vùng: mép trên với LONG, mép dưới với SHORT. Phí gồm phí sàn hai chiều, trượt giá mỗi chiều (ít nhất một nửa spread quan sát) và funding phải trả trong thời gian giữ dự kiến. Khoản funding có thể nhận không được dùng để qua cổng. Đây cũng là cách bộ tối ưu WAVE tính `net_rr1`.
2. **Thu hẹp vùng thay vì bỏ setup.** Nếu một phần vùng vẫn đạt chuẩn, vùng chỉ giữ phần đó. Với LONG, giá vào cao nhất là `(TP + m × SL) / ((1 + m)(1 + k))`, trong đó m là `MIN_NET_RR` và k là phí tính theo tỉ lệ giá. Với SHORT, giá vào thấp nhất là `(TP + m × SL) / ((1 + m)(1 − k))`. Lý do từ chối được ghi là `net_rr_worst_fill`. Với scalp, nhật ký quyết định ghi kết quả `rejected_rr`.
3. **Chốt toàn bộ tại TP.** Policy `rr-guard-v1` không chốt một phần dưới TP, nên lệnh chạm TP nhận đúng R:R đã qua cổng. Dời SL về giá vào và time stop vẫn giữ nguyên. Hai lối thoát này tạo lệnh gần hòa vốn, không phải lệnh thắng nhỏ. Với lệnh khớp theo báo giá, `PLAN_PARTIAL_TP_FRACTION=1` đóng toàn bộ tại TP1, còn `0` giữ toàn bộ tới TP2.
4. **Lab thoát lệnh chỉ đề xuất phương án đạt chuẩn.** Ba phương án mới đều chốt toàn bộ tại TP và chỉ khác cách bảo vệ vốn: không dời SL về giá vào, dời sau 1.2R, hoặc giữ lâu hơn. Ba phương án cũ chốt một phần dưới TP. Chúng vẫn được đo để so sánh nhưng không được chọn khi `MIN_NET_RR > 0`.

Lệnh đã đăng ký giữ policy lúc đăng ký. Chỉ lệnh mới theo policy mới.

## Bật trên máy của bạn

Nếu tệp `.env` được chép từ `.env.example` cũ, nó vẫn ghim policy cũ. Sửa ba dòng này rồi khởi động lại scanner:

| Dòng trong `.env` | Giá trị mới |
| --- | --- |
| `PLAN_POLICY_VERSION` | `rr-guard-v1` |
| `PLAN_PARTIAL_TP_R` | `0` |
| `PLAN_PARTIAL_TP_FRACTION` | `1` |

Cổng R:R ròng đã chạy ngay khi cập nhật mã, kể cả với `.env` cũ. Nó dùng `MIN_NET_RR`, hoặc `MIN_QUALIFIED_RR` nếu chưa có `MIN_NET_RR`. Nếu đặt `PLAN_POLICY_VERSION=rr-guard-v1` mà vẫn để mức chốt một phần, scanner dừng ngay khi khởi động và báo dòng cần sửa.

Mã nguồn trong danh sách băm phiên đã thay đổi. Phiên forward trial, cohort, scalp research hoặc market session đang khóa mã sẽ từ chối chạy tiếp. Hoàn tất phiên cũ bằng commit cũ, hoặc mở phiên mới.

## Quay lại cách cũ

| Muốn | Đặt |
| --- | --- |
| Bỏ cổng R:R ròng, dùng lại cổng R:R thô cũ (A ≥ 1.0, B ≥ `MIN_QUALIFIED_RR`) | `MIN_NET_RR=0` |
| Chốt 50% ở 0.8R như trước | `PLAN_POLICY_VERSION=confirmed-partial-v1`, `PLAN_PARTIAL_TP_R=0.8`, `PLAN_PARTIAL_TP_FRACTION=0.5` |

## Đo trên dữ liệu của bạn

```powershell
python learning_cli.py rr-audit
python learning_cli.py rr-audit --since-days 30 --output rr-audit.json
```

Lệnh mở cơ sở dữ liệu ở chế độ chỉ đọc. Mỗi nhóm (toàn bộ, theo `strategy_type`, theo `policy_version`, theo `allocation_status` của tài khoản paper: được cấp vốn `CLOSED`, bị chặn do tương quan, do rủi ro stress, bị sàn từ chối…) có:

| Trường | Ý nghĩa |
| --- | --- |
| `average_win_net_r`, `average_loss_net_r`, `payoff_ratio` | R ròng trung bình của lệnh thắng, của lệnh thua, và tỉ lệ giữa hai số |
| `wins_below_min_net_rr` | Số lệnh thắng nhận ít hơn `MIN_NET_RR` |
| `fills_below_min_net_rr` | Số lệnh có R:R tại giá khớp dưới ngưỡng khi tính lại bằng chi phí đã quan sát |
| `target_exits` | Với lệnh chạm TP: R:R tại tâm vùng, tại giá khớp, R gộp đã chốt và R ròng. Khoảng chênh giữa các bước cho biết R mất ở entry, ở cách thoát hay ở phí |
| `expectancy_net_r` | R ròng trung bình mỗi lệnh đã khớp và đóng trong mẫu |
| `account.payoff_ratio` | Tỉ lệ lãi trung bình của vị thế thắng trên lỗ trung bình của vị thế thua, tính bằng USDT |

Để so sánh vùng vào và cách thoát trên các cơ hội đã ghi, chạy lệnh sau.

```powershell
python learning_cli.py rr-guard-replay --output rr-guard-replay.json
```

`rr-guard-replay-v2` giữ `all.registered` và `all.rr_guard` cho tín hiệu nến đã đăng ký. Chỉ dùng dự toán tại quyết định để xét cổng. Funding thực tế có dấu được tính cho phần vị thế đang giữ. Xem `funding` để biết số liệu nào còn phải ước tính. SCALP nằm riêng trong `quote_execution` và cần chuỗi bid/ask để phát lại.

Với dữ liệu thu từ Alpha.34, `factorial` so sánh bốn phương án trên cùng tập cơ hội trước cổng. Xem [cách đọc ma trận 2×2 và kiểm tra sổ vốn](ALPHA_34.md). Tín hiệu thiếu vùng gốc không được dùng để suy ra tác động của cổng.

## Giới hạn

- R:R cao hơn thường đi kèm tỉ lệ thắng thấp hơn và ít lệnh hơn. Chỉ kỳ vọng R ròng mỗi lệnh, đo trên dữ liệu mới, mới cho biết thay đổi có tốt hơn không.
- Phí và funding trong cổng là ước tính lúc vào lệnh. Giá nhảy qua SL vẫn có thể làm lỗ vượt 1R.
- Thu hẹp vùng làm lệnh khớp ít hơn, vì giá phải hồi sâu hơn.

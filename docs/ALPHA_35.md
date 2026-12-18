# Alpha.35 · Kiểm tra giá vào, xác nhận hướng và chốt lời

Bản này chỉ chạy PAPER. Cấu hình mặc định vẫn dùng `rr-guard-v1`, chốt toàn bộ tại TP1 với `MIN_NET_RR=1.20`. Một tín hiệu có thể bị từ chối, hết hạn trước khi khớp hoặc được theo dõi nhưng không được cấp vốn. Mỗi trường hợp có nguyên nhân riêng.

## So hai giai đoạn trên cùng một bản chụp

Chạy từ thư mục gốc với một bản sao SQLite. Thay đường dẫn và mốc UTC tính bằng mili giây cho lần đổi cấu hình cần kiểm tra.

```sh
python learning_cli.py rr-audit --db snapshot.db --split-at-ms 1764547200000 --output periods.json
```

Mốc phân nhóm là `signal_time_ms`. Tín hiệu đúng mốc thuộc nhóm sau. Lệnh đóng muộn vẫn thuộc nhóm lúc phát tín hiệu. Tuỳ chọn `--since-days` sử dụng ngày đóng và không dùng chung với `--split-at-ms`. Báo cáo dùng phí và trượt giá của cấu hình đang chạy, spread và funding quyết định lấy từ bản ghi. So sánh các giai đoạn có độ dài khác nhau bằng tỷ lệ và lưu ý các lệnh còn mở.

| Trường | Cách đọc |
| --- | --- |
| `registered`, `touches`, `fills` | Số đăng ký, chạm vùng, khớp theo WAVE và SCALP |
| `statuses` | Tách chưa chạm, thiếu xác nhận, chờ, đang mở và các kiểu thoát |
| `mean_width_atr`, `below_tenth_atr` | Độ rộng vùng WAVE theo ATR, số vùng hẹp dưới 0,1 ATR |
| `closed.payoff_ratio` | Trung bình R ròng của lệnh thắng chia cho độ lớn R ròng trung bình của lệnh thua |
| `funded_closed`, `funded_payoff`, `funded_net_usdt` | Chỉ vị thế đã được cấp vốn và đóng trong tài khoản PAPER |
| `execution_reasons`, `allocations` | Giới hạn sàn, độ sâu, nến cũ và các giới hạn rủi ro |
| `comparison.eligible_zones` | Số vùng WAVE có thể vào sau khi tính tiền phí, trước khi đọc nến tương lai |
| `comparison.replay` | Mô phỏng từng nhánh trên cùng tập kế hoạch có đủ nến và không có khoảng trống funding được phát hiện |

Chỉ so các kế hoạch đã đăng ký, có đủ thông tin chi phí tại quyết định. Vùng đã bị thu hẹp trong lịch sử vẫn giữ nguyên khi đánh giá lại. Không thể phục dựng các cơ hội chưa được ghi. Xem thêm `rr-guard-replay` và bảng `paper_rr_opportunities` cho cơ hội **trước** khi lọc. Bản sao thiếu nến sẽ báo `missing_bars`. Bản sao có lịch sử funding và vòng đời hợp đồng nhưng thiếu bảng kiểm tra lịch funding chỉ báo số khớp trước quyết toán. Khi thiếu toàn bộ lịch sử funding, xem nhãn `estimated` hoặc `unknown` trong báo cáo. Mô phỏng theo nến không phân bổ vốn và không giả định khớp SCALP từ râu nến.

## WAVE · Thử chốt lời linh hoạt

Chỉ chọn cho một lượt PAPER riêng. Các kế hoạch cũ tiếp tục dùng tham số đã lưu. Cấu hình sau giữ tỷ lệ chốt 50% và cho phép dời thời điểm chốt đầu tiên khi cần. Tỷ lệ chốt tại TP1 của SCALP cũng dùng biến phần trăm chung. Dùng `SWING_ONLY` trên bản sao riêng nếu chỉ muốn thử WAVE.

```dotenv
PLAN_POLICY_VERSION=rr-adaptive-v1
PLAN_PARTIAL_TP_R=0.8
PLAN_PARTIAL_TP_FRACTION=0.5
MIN_NET_RR=1.20
```

Ví dụ một lệnh có TP1 ở 1,5R. Chốt một nửa ở 0,8R rồi chốt phần còn lại ở 1,5R chỉ trả 1,15R trước phí. Nếu chi phí bằng 0,07R, phần thưởng gộp cần đạt ít nhất 1,354R để tỷ lệ ròng đạt 1,2. Với tỷ lệ chốt 50%, mốc chốt đầu cần đạt ít nhất 1,208R ở giá khớp đó.

1. Tìm phần vùng gốc vẫn đủ R:R khi giữ tới TP1. Bỏ qua nếu không còn giá đạt chuẩn.
2. Tính mốc chốt đầu sớm nhất tại hai mép vùng. Với tỷ lệ chốt `f`, yêu cầu `m`, tổng chi phí theo R là `c`, và khoảng cách đến TP1 là `T`, mốc phải ít nhất bằng `(m + (1 + m) × c − (1 − f) × T) / f`. Làm tròn lên 0,001R rồi kiểm tra lại hai mép. Nếu TP1 đến trước mốc này thì đóng toàn bộ tại TP1.
3. Giữ nguyên SL và TP1 đã hiệu chỉnh theo dữ liệu thị trường. Giữ quy tắc dời SL về entry đang cấu hình. Thoát sớm, trượt giá và funding thực tế vẫn có thể làm payoff thấp hơn yêu cầu.
4. Mặc định chỉ hiển thị điểm đồng thuận. Nếu bật riêng `WAVE_DIRECTION_RANK=true` cùng `rr-adaptive-v1`, trong cùng hạng và cùng phần nguyên của điểm setup, bot ưu tiên hướng được cả khung 15m và 1h ủng hộ. Mỗi nhóm chỉ báo có một phiếu, loại tín hiệu MACD trùng, bỏ qua khung thiếu hoặc quá cũ. Điểm từ −1 đến +1 biểu thị hướng và mức đồng thuận. Đây không phải xác suất thắng.
5. Ngoài xác nhận qua tâm vùng, cho phép giá tốt hơn khi nến tiếp theo quét đỉnh hoặc đáy nến trước rồi đóng cửa đảo chiều trong 25% biên độ có lợi, vẫn trong vùng đạt R:R. Không dùng nến trùng thời điểm ra quyết định. Không dùng cực trị của nến xác nhận để tính TP/SL sau khớp.

Trong báo cáo theo giai đoạn, `fixed` dùng mốc đã lưu, `adaptive_exit_only` thay mốc chốt, `adaptive` thử thêm xác nhận đảo chiều và `full` giữ tới TP1. So sánh trên vùng cũ không mô phỏng lại xếp hạng toàn thị trường. Để quay lại chốt một phần cố định, dùng `confirmed-partial-v1` với hai thông số chốt như trước. Để dùng mặc định, chọn `rr-guard-v1` cùng `PLAN_PARTIAL_TP_R=0` và `PLAN_PARTIAL_TP_FRACTION=1`.

## SCALP · Phân biệt tín hiệu đẹp và giá có thể khớp

Với giá 100, ATR 0,5, SL 99,60 và TP 100,48, chi phí 5 bps phí và 2 bps trượt giá mỗi chiều làm 1,2R thô tại giá 100 chỉ còn khoảng 0,63R ròng. Vùng 99,875–100,05 không có giá đạt 1,2R ròng. Hạ ngưỡng để tăng số khớp sẽ thay đổi rủi ro của phép thử.

- `SCALP_ENTRY_QUALITY=true` ưu tiên vùng đạt yêu cầu trước khi lấy top N. Lọc theo bước giá, phí hai chiều, trượt giá, funding phải trả và kiểm tra lại theo spread lúc khớp. Giới hạn giá khi đi qua nhiều mức sổ lệnh. Không tiếp tục chờ nếu giá có thể thoát đã chạm SL hoặc TP1 trước lúc vào.
- Nếu vòng quét kéo dài từ một phút hoặc nến nhỏ đã cũ, lấy lại dữ liệu một lần cho danh sách ngắn và tính lại tín hiệu. Không ghi đè mốc dữ liệu WAVE. Xem `scalp_refresh` để phân biệt tín hiệu còn hợp lệ và mất xác nhận.
- `SCALP_RECLAIM=false` giữ nhánh thử nghiệm tắt. Nếu bật cùng kiểm tra chất lượng, RSI-2 hồi từ cực trị cần thêm áp lực giá và khối lượng. Chỉ cân nhắc dời TP1 khi vùng cũ bị loại, giá đã hồi sau khi quét biên 5m, chốt toàn bộ tại TP1 và còn khoảng trống trước điểm xoay đã xác nhận và TP2.
- Tắt `SCALP_ENTRY_QUALITY` để so lại cách chọn tín hiệu. Việc kiểm tra phí, funding và bước giá lúc đăng ký vẫn áp dụng khi bật cổng R:R. Không dùng `MIN_NET_RR=0` để né kiểm soát vốn.

## Thử nghiệm SCALP độc lập

Tải các tệp ZIP và `.CHECKSUM` từ [kho Binance UM](https://data.binance.vision/?prefix=data/futures/um/monthly/) vào cùng một thư mục. Mỗi tháng cần nến 1m và fundingRate cho BTC, ETH, SOL, XRP, BNB và DOGE định giá USDT. Chạy với cấu hình mặc định, không tải tệp môi trường riêng.

```sh
SCANNER_SKIP_DOTENV=1 python -m scripts.compare_scalp_entries archives --months 2025-09 2025-10
SCANNER_SKIP_DOTENV=1 python -m scripts.compare_scalp_entries archives --months 2025-11 2025-12
```

| Khoảng dữ liệu | Nhánh | Kế hoạch sau giới hạn mỗi mã | Khớp | Tổng R ròng |
| --- | --- | ---: | ---: | ---: |
| 09–10/2025, phát triển | Alpha.34 | 20 | 8 | −2,59 |
| 09–10/2025, phát triển | Alpha.35 | 22 | 7 | +1,53 |
| 09–10/2025, phát triển | Thử hồi phục | 24 | 7 | +1,53 |
| 11–12/2025, đánh giá riêng | Alpha.34 | 12 | 1 | −1,65 |
| 11–12/2025, đánh giá riêng | Alpha.35 | 13 | 1 | −1,65 |
| 11–12/2025, đánh giá riêng | Thử hồi phục | 16 | 1 | −1,65 |

Quét mỗi 5 phút sau 240 giờ làm nóng. Mô phỏng báo giá bằng giá mở nến 1 phút kế tiếp với spread giả định 2 bps. Tính phí 5 bps, trượt giá 2 bps mỗi bên và funding lịch sử trong khoảng giữ lệnh. Một kế hoạch hoạt động mỗi mã. Không mô phỏng độ sâu sổ lệnh, giới hạn vốn, top N toàn sàn, độ trễ VPS hay bước giá từng hợp đồng. Tổng R đo theo khoảng cách đến SL, không quy đổi sang số dư tài khoản. Một lần khớp trên tập đánh giá riêng chưa đủ để kết luận về hiệu quả hoặc tỷ lệ dự đoán đúng.

## Kiểm tra hướng giá độc lập

Dùng cùng bộ lưu trữ sáu mã, lấy một mẫu mỗi sáu giờ sau khi có 240 nến giờ. Mỗi thời điểm chỉ dùng 240 nến 15m và 240 nến 1h đã đóng. Đo hướng thay đổi từ giá mở nến phút kế tiếp tới 60 phút sau, tính cả các lần giá đứng yên vào mẫu số.

```sh
SCANNER_SKIP_DOTENV=1 python -m scripts.compare_wave_direction archives --months 2025-11 2025-12
```

Trên 1.224 mẫu, hai khung đồng thuận 724 lần. Điểm mới đoán đúng 322 lần (44,5%), so với hướng từ điểm xu hướng 1h đúng 320 lần (44,2%) cùng tập con. Có ba lần giá đứng yên. Các thời điểm được chọn theo lịch cố định, chưa lọc theo điều kiện vào WAVE. Chênh lệch hai lần chưa đủ để dùng hướng giá làm tiêu chí xếp hạng mặc định.

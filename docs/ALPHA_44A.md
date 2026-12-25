# Alpha.44A · Nghiệm thu PAPER trước G0

`paper-aa-v3` kiểm tra riêng hai việc. Phát lại cùng 10 đầu vào mô phỏng ở hai tiến trình cách ly để so quyết định, giao dịch, vị thế, các bút toán và số dư. Sau đó đối chiếu tải hai phiên đo trên máy cần nghiệm thu. Hai ngày đo có thể khác nhau về thị trường, số mã và tải nền. `ready` chỉ cho biết các kiểm tra đạt trên mẫu đã đo. Kết quả không chứa PnL và không tự mở G0.

## Alpha.44E-1 · Chứng cứ đủ vòng

Bản v3 giữ các ngưỡng và cách chia nhóm của v2. Mỗi phía có dãy `cycle_seq` từ 1 theo `aa_run`, tăng trước khi vào hàng đợi. Khi dừng bình thường, bộ ghi chờ hàng đợi xử lý xong, ghi dấu WAVE của ON rồi ghi đúng một `cycle_end` cho từng phiên OFF và ON. Dấu này gồm mã phiên, chế độ, dấu thời gian đầu và cuối, tổng số lần thử ghi và bộ đếm lỗi cuối cùng. Hai phía có thể có số vòng khác nhau.

Biên nhận giữ dãy số và dấu cuối của từng phía để kiểm tra lại. `missing_cycle_end`, `multiple_cycle_ends`, `invalid_cycle_end`, `incomplete_cycles` hoặc `observer_loss` chặn nghiệm thu. Bản sao giữa phiên không thay được bản đã đóng. Không nối tệp, thêm dấu hoặc đánh lại số vòng. Giữ tệp gốc và đo lại phía bị ảnh hưởng trên cùng commit và cấu hình nếu có thể.

Chỉ dùng `aa.read_cycles(..., archived_v2=True)` và `aa.verify(..., archived_v2=True)` để kiểm tra hồ sơ lưu trữ v2 với danh tính gốc. Không suy ra tính đầy đủ của vòng cuối từ v2. Lệnh tạo biên nhận và xác minh cho kỳ mới luôn dùng v3. Giữ nguyên chương trình đã khóa nếu đang có kỳ nghiên cứu.

## Alpha.44E-2 · Đối chiếu cấu hình

OFF, ON, bước xác minh và khóa G0 dùng cùng dấu vân tay của các giá trị hiệu lực sau khi đọc cấu hình. Các nhóm được khai báo trong [aa_identity.py](../learning/capture/aa_identity.py). Chúng bao gồm SHA triển khai, tập mã, ngưỡng khối lượng, thanh khoản, retest, định tuyến, chi phí, vốn, thời gian và tải. Giá trị số `2` và `2.0` của cùng tham số thực cho cùng kết quả. Không cần đồng nhất đường dẫn tệp. Không dùng khóa API, mật khẩu hoặc toàn bộ môi trường làm đầu vào.

- Mỗi vòng ghi mã băm tổng. Dấu cuối ghi thêm mã băm từng trường một lần. `different_settings` ở mỗi phía chỉ liệt kê tên trường khác với máy xác minh. Ví dụ `LIQUIDITY.max_entry_distance_atr` ứng với `MAX_ENTRY_DISTANCE_ATR`, `SCANNER.min_quote_volume_usdt` ứng với `MIN_QUOTE_VOLUME_USDT`.
- Nếu có `invalid_settings_manifest` hoặc `source_or_mode_mismatch`, kiểm tra nguồn tệp, SHA và giá trị hiệu lực trên cả ba tiến trình. Cấu hình tải như `TA_WORKERS` có thể mặc định theo CPU. Trên máy phân tích cần tái lập giá trị của máy đo. Đối chiếu SHA với mã thực sự triển khai vì biến môi trường không chứng thực nội dung tệp.
- Không sửa danh tính trên tệp cũ. Hai phiên phải cùng bản hoàn chỉnh, kể cả khi thử các commit khác nhau trong chuỗi 44E. Cách đọc dữ liệu v2 và định dạng khóa thử nghiệm v1 giữ nguyên.

## Thu hai phiên mới

**Cả phiên nền và phiên ghi cũ đều phải đo lại khi chuyển sang commit mới.** Không dùng biên nhận v1/v2, nối tệp cũ, sửa danh tính hoặc bổ sung thủ công trường còn thiếu.

1. Chọn cùng commit đã kiểm thử và cấu hình A trong [kế hoạch](ALPHA_41_46_PLAN.md). Đặt `SCANNER_COMMIT_SHA` đúng với commit triển khai, tắt tự nâng cấp và quản trị tự động. Đảm bảo máy đo và máy phân tích cùng `DATA_CANDLE_CLOSE_GRACE_MS` (mặc định 2.000 ms). Không thay cờ máy chính để ép qua kiểm tra.
2. Thu theo [Alpha.37B](ALPHA_37B.md). Mỗi phiên dùng tệp mới, một lần khởi động riêng, dự kiến 24–48 giờ. Phiên nền chỉ đặt `PAPER_METRICS_PATH`. Phiên ghi chỉ đặt `PAPER_OBSERVATION_PATH`. Giữ cả vòng khởi động. Khoảng từ dấu vòng đầu đến dấu vòng cuối phải đủ 24 giờ ở mỗi phía. Mỗi tiến trình ghi một mã `aa_run` riêng để phát hiện việc nối nhiều lần chạy.
3. Dừng bình thường để có dấu cuối. Sao lưu cặp dữ liệu PAPER và nhật ký phiên ghi theo [Alpha.41](ALPHA_41.md). Trên bản sao tĩnh, dùng cùng môi trường cấu hình và đường dẫn đầu ra mới ngoài Git.

```bash
python -m learning.paper_lab.aa --baseline reports/off.db --observed reports/on/journal.db --paper reports/on/paper.db --output reports/aa.json
```

## Chọn giờ khởi động cho cả OFF và ON

Tính từ **dấu vòng đầu**, không tính từ lúc gọi lệnh khởi động. Với `g = 2.000 ms` và vòng đầu khoảng 990 giây, tránh 2 giây đầu và giây 810–899 tính từ mỗi mốc UTC `:00`, `:15`, `:30`, `:45`. Vòng thứ hai có thể nhảy qua trọn một khoảng theo đồng hồ gốc hoặc theo k và làm cả phiên bị `unobserved_interval`.

Nhắm vòng đầu vào phút 7–9 trong khoảng, ví dụ 00:07–00:09 UTC. Nếu dịch vụ mất 5–7 phút để vào vòng đầu, có thể khởi động vào khoảng 00:02 UTC. Đo lại thời gian nạp khi cơ sở dữ liệu lớn lên. Cần tính cả thời gian nghỉ. Trong phép thử với 989,6 giây quét và 5 giây nghỉ, khoảng cách hai dấu là 994,6 giây. Từ giây 805,4 trở đi đã có thể mất khoảng, kể cả các giây 806–809 mà phép thử cách 15 giây bỏ sót. Kiểm tra hai dấu đầu theo cả hai đồng hồ. Nếu đã mất khoảng, giữ bằng chứng và đo lại bằng tệp mới. Không cắt vòng đầu.

## Dung lượng và bản sao

- Nhật ký OFF và ON dùng SQLite WAL trên đĩa cục bộ. Mỗi phiên dùng một tệp nhật ký chính. Không xoay tệp hoặc khởi động lại giữa phiên. `PAPER_OBSERVATION_MAX_MIB` là số nguyên 1–65536, mặc định 4096 MiB cho tệp chính. Đặt trước khi chạy. Giá trị sai hoặc hết chỗ làm mất ghi và chặn nghiệm thu. SQLite không cấp phát trước dung lượng này.
- Với 1,34 MiB × 36 lô/giờ, 48 giờ cần khoảng 2,26 GiB trước phần phụ. Giữ nguyên JSON và toàn bộ lô để tránh thêm chi phí nén hoặc đổi trình đọc. **G0 30 ngày** cần khoảng 34 GiB. Nếu được duyệt sau A/A, dùng tệp mới và đặt `PAPER_OBSERVATION_MAX_MIB=49152` (48 GiB) từ đầu. Nếu giữ cả hai bản lưu ngày 14/28 cùng tệp chính trên một ổ, riêng ba nhật ký đã cần khoảng 82 GiB. Tính thêm dung lượng PAPER, WAL, phần tăng thực tế và chỗ phục hồi. Dùng ổ khác cho bản sao nếu thiếu chỗ. Sao lưu trước hạn lưu 35 ngày. Ngày 30 đọc lại biên nhận ngày 28 theo [44D](ALPHA_44D.md).
- Theo dõi cả tệp chính, `-wal`, `-shm` và log mất ghi. Đóng lượt đọc sớm vì nó có thể giữ WAL. Tệp chính bị giới hạn theo số trang. WAL có ngưỡng riêng cùng kích thước, kiểm tra trước mỗi lượt ghi nên có thể vượt thêm một giao dịch. Dự trù riêng phần này. Không xóa tệp phụ hoặc sao chép riêng tệp chính đang ghi.
- Dừng bình thường để có `cycle_end` cho cả hai phiên và `wave_end` cho ON. Dùng SQLite backup cho OFF và `archive` rồi `verify-archive --restore-to` theo [41](ALPHA_41.md) cho cặp ON. Chỉ đọc bản sao tĩnh đã kiểm tra. Khi chụp giữa kỳ G0, cần biên nhận kế tiếp sau mốc và phải đối chiếu mốc của hai tệp vì chúng được chụp riêng. Ảnh giữa phiên không thay được dấu cuối phiên ON.

## Cách tính

- Gọi `g` là `DATA_QUALITY.candle_close_grace_ms` trong danh tính đo. Với từng dấu thời gian theo thứ tự tăng, tính `k = (stamp - g) // 900000`. Dòng đầu và mỗi lần k tăng thuộc `first`, các dòng còn lại thuộc `rest`. Nếu g bằng 2 giây, vòng ở +195 ms có thể vẫn thuộc khoảng trước và vòng ở +63 giây mới là vòng đầu khoảng mới. Vòng khởi động luôn nằm trong `first`, đồng thời được báo riêng ở `startup_ms`.
- Bắt buộc cả hai nhóm ở cả hai phiên, mỗi nhóm ít nhất 20 vòng. Dùng phân vị theo hạng làm tròn lên. Với từng nhóm đủ mẫu, p95 thời gian toàn vòng phiên ghi vượt 1,10 lần nền thì dừng. Đúng 1,10 lần vẫn đạt điều kiện này.
- So số mã theo `abs(a - b) / min(a, b)`. p50 toàn phiên và p50 từng nhóm lệch tối đa 1%. p05 và p95 từng nhóm lệch tối đa 2%. Mỗi lần vượt được nêu trong `insufficient`, chẳng hạn `symbols:first:p95`.
- Đối chiếu nhãn bằng `ta_cache` sau khi chia nhóm. Vòng nặng khi `2 * (total - reused) >= total`. Vòng nhẹ trong `first` hoặc vòng nặng trong `rest` đều tính là lệch. Mỗi nhóm của mỗi phiên cho phép tối đa 2% lệch. Không chuyển nhóm theo cache. Thiếu cache, tổng không dương, số đếm sai kiểu hoặc `reused` ngoài đoạn từ 0 đến `total` là lỗi đầu vào.

## Đọc biên nhận

| Kết quả | Ý nghĩa và cách xử lý |
|---|---|
| `ready` · mã 0 | Lưu biên nhận cùng bằng chứng ngoài Git. Kiểm tra nguồn, phiên bản và tải trước [G0](ALPHA_44D.md). |
| `collect` · mã 2 | Thiếu mẫu, chưa đủ giờ hoặc tải, nhãn không tương đương. **Đo lại phiên cần thay bằng tệp mới.** Nếu đổi commit hoặc cấu hình, đo lại cả hai. |
| Lỗi đầu vào · mã 2 | Lệnh báo lỗi, không cấp biên nhận. Kiểm tra đường dẫn, định dạng, trường cache và mã tiến trình. |
| `stop` · mã 3 | Xử lý các lỗi trong `blockers` trước. Kết quả này ưu tiên hơn `collect`. Vẫn đọc `insufficient` để biết vấn đề tải cùng xuất hiện. |

Thiếu trọn một khoảng 15 phút theo đồng hồ gốc hoặc theo k, dấu trùng, lẫn lần khởi động, khác nguồn hoặc chế độ đo, mất lô, thiếu nhật ký hay đối soát sai đều chặn nghiệm thu.

Trong `report.baseline.groups` và `report.observed.groups`, đọc `cache_mismatches` trên `n` cho từng nhóm. Ví dụ `cache_mismatch:observed:rest` chỉ nhóm còn lại của phiên ghi vượt 2%. Mỗi dòng `loads` lưu ba số theo thứ tự số mã, số vòng, số vòng nặng. Khi xác minh, hệ thống tính lại phân vị số mã, số vòng lệch và quyết định. Mã băm giúp kiểm tra tính nhất quán. Người vận hành vẫn phải xác nhận nguồn dữ liệu.

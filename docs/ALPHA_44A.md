# Alpha.44A · Nghiệm thu PAPER trước G0

`paper-aa-v2` kiểm tra riêng hai việc. Phát lại cùng 10 đầu vào mô phỏng ở hai tiến trình cách ly để so quyết định, giao dịch, vị thế, các bút toán và số dư. Sau đó đối chiếu tải hai phiên đo trên máy cần nghiệm thu. Hai ngày đo có thể khác nhau về thị trường, số mã và tải nền. `ready` chỉ cho biết các kiểm tra đạt trên mẫu đã đo. Kết quả không chứa PnL và không tự mở G0.

## Thu hai phiên mới

**Cả phiên nền và phiên ghi cũ đều phải đo lại khi chuyển sang commit mới.** Không dùng biên nhận v1, nối tệp cũ, sửa danh tính hoặc bổ sung thủ công trường còn thiếu.

1. Chọn cùng commit đã kiểm thử và cấu hình A trong [kế hoạch](ALPHA_41_46_PLAN.md). Đặt `SCANNER_COMMIT_SHA` đúng với commit triển khai, tắt tự nâng cấp và quản trị tự động. Đảm bảo máy đo và máy phân tích cùng `DATA_CANDLE_CLOSE_GRACE_MS` (mặc định 2.000 ms). Không thay cờ máy chính để ép qua kiểm tra.
2. Thu theo [Alpha.37B](ALPHA_37B.md). Mỗi phiên dùng tệp mới, một lần khởi động riêng, dự kiến 24–48 giờ. Phiên nền chỉ đặt `PAPER_METRICS_PATH`. Phiên ghi chỉ đặt `PAPER_OBSERVATION_PATH`. Giữ cả vòng khởi động. Khoảng từ dấu vòng đầu đến dấu vòng cuối phải đủ 24 giờ ở mỗi phía. Mỗi tiến trình ghi một mã `aa_run` riêng để phát hiện việc nối nhiều lần chạy.
3. Dừng bình thường để có dấu cuối. Sao lưu cặp dữ liệu PAPER và nhật ký phiên ghi theo [Alpha.41](ALPHA_41.md). Trên bản sao tĩnh, dùng cùng môi trường cấu hình và đường dẫn đầu ra mới ngoài Git.

```bash
python -m learning.paper_lab.aa --baseline reports/off.db --observed reports/on/journal.db --paper reports/on/paper.db --output reports/aa.json
```

## Cách tính

- Gọi `g` là `DATA_QUALITY.candle_close_grace_ms` trong danh tính đo. Với từng dấu thời gian theo thứ tự tăng, tính `k = (stamp - g) // 900000`. Dòng đầu và mỗi lần k tăng thuộc `first`, các dòng còn lại thuộc `rest`. Nếu g bằng 2 giây, vòng ở +195 ms có thể vẫn thuộc khoảng trước và vòng ở +63 giây mới là vòng đầu khoảng mới. Vòng khởi động luôn nằm trong `first`, đồng thời được báo riêng ở `startup_ms`.
- Bắt buộc cả hai nhóm ở cả hai phiên, mỗi nhóm ít nhất 20 vòng. Dùng phân vị theo hạng làm tròn lên. Với từng nhóm đủ mẫu, p95 thời gian toàn vòng phiên ghi vượt 1,10 lần nền thì dừng. Đúng 1,10 lần vẫn đạt điều kiện này.
- So số mã theo `abs(a - b) / min(a, b)`. p50 toàn phiên và p50 từng nhóm lệch tối đa 1%. p05 và p95 từng nhóm lệch tối đa 2%. Mỗi lần vượt được nêu trong `insufficient`, chẳng hạn `symbols:first:p95`.
- Đối chiếu nhãn bằng `ta_cache` sau khi chia nhóm. Vòng nặng khi `2 * (total - reused) >= total`. Vòng nhẹ trong `first` hoặc vòng nặng trong `rest` đều tính là lệch. Mỗi nhóm của mỗi phiên cho phép tối đa 2% lệch. Không chuyển nhóm theo cache. Thiếu cache, tổng không dương, số đếm sai kiểu hoặc `reused` ngoài đoạn từ 0 đến `total` là lỗi đầu vào.

## Đọc biên nhận

| Kết quả | Ý nghĩa và cách xử lý |
|---|---|
| `ready` · mã 0 | Lưu biên nhận cùng bằng chứng ngoài Git. Kiểm tra nguồn, phiên bản và tải trước [G0](ALPHA_44D.md). |
| `collect` · mã 2 | Thiếu mẫu, chưa đủ giờ hoặc tải, nhãn không tương đương. Nếu phiên còn chạy, có thể tiếp tục đo. **Nếu phiên đã đóng, đo lại phiên cần thay bằng tệp mới.** Nếu đổi commit hoặc cấu hình, đo lại cả hai. |
| Lỗi đầu vào · mã 2 | Lệnh báo lỗi, không cấp biên nhận. Kiểm tra đường dẫn, định dạng, trường cache và mã tiến trình. |
| `stop` · mã 3 | Xử lý các lỗi trong `blockers` trước. Kết quả này ưu tiên hơn `collect`. Vẫn đọc `insufficient` để biết vấn đề tải cùng xuất hiện. |

Thiếu trọn một khoảng 15 phút theo đồng hồ gốc hoặc theo k, dấu trùng, lẫn lần khởi động, khác nguồn hoặc chế độ đo, mất lô, thiếu nhật ký hay đối soát sai đều chặn nghiệm thu.

Trong `report.baseline.groups` và `report.observed.groups`, đọc `cache_mismatches` trên `n` cho từng nhóm. Ví dụ `cache_mismatch:observed:rest` chỉ nhóm còn lại của phiên ghi vượt 2%. Mỗi dòng `loads` lưu ba số theo thứ tự số mã, số vòng, số vòng nặng. Khi xác minh, hệ thống tính lại phân vị số mã, số vòng lệch và quyết định. Mã băm giúp kiểm tra tính nhất quán. Người vận hành vẫn phải xác nhận nguồn dữ liệu.

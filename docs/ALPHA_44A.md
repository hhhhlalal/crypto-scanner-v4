# Alpha.44A · Nghiệm thu PAPER trước G0

Dùng cùng commit và cấu hình A đã chốt trong [kế hoạch](ALPHA_41_46_PLAN.md). Ghi đúng `SCANNER_COMMIT_SHA`, tắt tự nâng cấp và quản trị tự động. Không thay cờ của máy chính để ép qua kiểm tra. Chạy hai phiên đo độc lập theo [Alpha.37B](ALPHA_37B.md) trên máy cần nghiệm thu. Mỗi phiên dùng tệp mới.

- Phiên nền chỉ đặt `PAPER_METRICS_PATH`. Phiên ghi chỉ đặt `PAPER_OBSERVATION_PATH`. Thu ban đầu 24–48 giờ mỗi phiên. Dừng ghi bình thường để có dấu cuối. Sao lưu cặp dữ liệu PAPER và nhật ký phiên ghi theo [Alpha.41](ALPHA_41.md).
- Dùng đúng môi trường cấu hình trên bản sao tĩnh. Lệnh tự chạy lại cùng 10 đầu vào mô phỏng ở hai tiến trình cách ly, so quyết định, giao dịch, vị thế, các bút toán và số dư. Đây là kiểm tra tính tương đương trên dữ liệu cố định. Hai phiên đo tải thực tế được so theo phút đầu chu kỳ 15 phút và số mã, không giả định thị trường hai ngày giống nhau.

```bash
python -m learning.paper_lab.aa --baseline reports/off.db --observed reports/on/journal.db --paper reports/on/paper.db --output reports/aa.json
```

Mã thoát 0 là đủ chứng cứ phần mềm, 2 là thiếu mẫu hoặc lỗi đầu vào và 3 là dừng. Đọc trường status để phân biệt. Mỗi nhóm cần ít nhất 20 vòng ở cả hai phía, p95 toàn vòng tăng trên 10% thì dừng. Mất lô, mất cả khoảng 15 phút, khác phiên bản, cấu hình hay sai lệch sổ đều chặn nghiệm thu. Không bỏ nhóm ít mẫu để đạt. Kết quả không chứa PnL và không tự mở kỳ. Lưu tệp cùng ảnh chụp ngoài Git. Mã băm kiểm tra tính nhất quán, người vận hành vẫn phải xác nhận nguồn dữ liệu của VPS.

# Binance USDⓈ-M Demo: kiểm tra trước khi đặt lệnh

Tool độc lập, không thay đổi scanner hoặc paper tracker. Không gửi lệnh thật hay
lệnh có thể khớp trên Testnet. Không có chế độ live. Bản demo này chưa đặt SL/TP;
hai mức chỉ được in để kiểm tra trước khi xây luồng khớp lệnh.

- Python 3.10+; fixture dùng thư viện chuẩn và API công khai của Binance Demo.
- Từ thư mục repo: `python -m futures_demo.binance_preview --fixture --symbol BTCUSDT`.
  Đây là tín hiệu giả định, không phải khuyến nghị giao dịch.
- Để thử với scanner, cài dependencies của repo rồi bỏ `--fixture`. Chỉ nhận
  setup retest hạng A có tính funding; không có setup thì không tạo payload.
  Scanner vẫn dùng dữ liệu công khai production; bộ đọc quy tắc và ký lệnh
  test chỉ dùng máy chủ Demo. Không cài API key thật vào môi trường này.
- `--signed-test` cần biến môi trường riêng `BINANCE_DEMO_API_KEY` và
  `BINANCE_DEMO_API_SECRET` trong kho bí mật của môi trường chạy. Không gửi
  khóa qua chat, commit hay ghi log. Chỉ xác nhận payload entry tại
  `/fapi/v1/order/test`, không đưa lệnh vào bộ khớp và không tạo vị thế.
- Kích thước tham chiếu: vốn 100 USDT, ngân sách lỗ 1 USDT, giá trị vị thế tối đa
  100 USDT, một entry, không DCA; ước tính phí, trượt giá và funding phải trả.
  Không làm tròn lên để đạt mức tối thiểu. Đây không phải giới hạn lỗ được
  bảo đảm khi khớp thực tế.

Unit test: `python -m unittest discover -s futures_demo/tests -v`.

Trước giai đoạn Demo có khớp lệnh: cần kiểm thử khớp một phần, xác nhận
stop-loss phía sàn, đối soát khi restart/mất phản hồi và chặn lệnh trùng.

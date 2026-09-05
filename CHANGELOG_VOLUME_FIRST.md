# Volume-first + Retest + Live Liquidity

## Luồng thông báo mới

1. Tin tức thị trường nổi bật và Fear & Greed.
2. Coin đang được đẩy/sập mạnh; giá phải đi cùng dòng volume.
3. Mỗi setup đạt chuẩn là một thông báo riêng. Nếu không có, hệ thống báo chờ.

## Logic tín hiệu

- Volume có hướng (buyer/seller), không còn cộng điểm bullish chỉ vì volume lớn.
- Trọng số: Volume 45%, Trend 30%, Derivatives 15%, News 10%.
- STRONG cần volume đúng phe, relative volume đủ lớn và đồng thuận đa khung.
- Shortlist được xác nhận thêm bằng taker `buyVol`/`sellVol` thật của Binance;
  phe taker ngược mạnh sẽ chặn setup.
- Bỏ backfill tín hiệu yếu.

## Entry và thanh khoản

- Entry là vùng chờ retest dựa trên hợp lưu POC/HVN/Value Area, breakout level,
  VWAP, EMA và Kijun; không mặc định dùng giá market hiện tại.
- Có Entry score, Setup score và trạng thái READY/WAIT_RETEST.
- Order book chỉ fetch cho shortlist, gom bid/ask thành cụm theo notional.
- Xác định imbalance, wall hỗ trợ entry và liquidity target theo hướng lệnh.
- Order book chỉ là lớp xác nhận phụ vì wall có thể bị rút/spoof.

## An toàn và vận hành

- Chuỗi ntfy được khóa để giữ đúng thứ tự 1 → 2 → 3+.
- Một message thất bại sẽ dừng chuỗi, tránh báo cáo bị mất phần đầu.
- `.env` thật và `.venv` không có trong gói bàn giao.
- `.env.example` chỉ chứa placeholder/cấu hình mẫu.

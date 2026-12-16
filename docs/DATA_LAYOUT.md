# Dữ liệu lưu ở đâu

[Mục lục tài liệu](README.md) · [Bản đồ mã nguồn](ARCHITECTURE.md) · [Bảng SQLite](SQLITE_TABLES.md)

Scanner ghi mọi thứ vào bốn thư mục cạnh nơi bạn chạy lệnh. Đường dẫn tương đối tính từ thư mục đang chạy, nên hãy chạy từ thư mục gốc dự án như trong [README](../README.md). Dịch vụ Linux chạy trong `/var/lib/crypto-scanner`, và bước preflight của `ops.service` báo lỗi nếu một đường dẫn ghi nằm ngoài thư mục đó. Git bỏ qua cả bốn thư mục.

```text
data/
  learning.db                 cơ sở dữ liệu học, gồm gần như mọi bảng
  archives/                   bản sao trước khi dọn dữ liệu cũ
  portfolio-research/         kết quả python -m portfolio_research
  feature_store/              bản chụp đặc trưng của FeatureStore
models/
  lgbm_trend_predictor.txt    mô hình xu hướng đang dùng
  candidates/                 mô hình ứng viên chờ thăng hạng
  economic_fill_shadow.txt    mô hình khả năng khớp, chế độ shadow
  economic_profit_shadow.txt  mô hình lợi nhuận, chế độ shadow
logs/
  scanner_YYYY-MM-DD.log      log xoay vòng mỗi ngày lúc 00:00
reports/                      báo cáo bạn tự xuất
```

## Đổi chỗ lưu

Đặt biến trong `.env` hoặc trong môi trường của dịch vụ. Đường dẫn tuyệt đối cũng dùng được.

| Nội dung | Biến | Mặc định | Khai báo ở |
| --- | --- | --- | --- |
| Cơ sở dữ liệu học | `LEARNING_DB_PATH` | `data/learning.db` | [config/base.py](../config/base.py) |
| Bản sao trước khi dọn | đi theo `LEARNING_DB_PATH` | `archives/` cạnh tệp cơ sở dữ liệu | [learning/storage/schema.py](../learning/storage/schema.py) |
| Mô hình xu hướng | `LEARNING_ACTIVE_MODEL_PATH` | `models/lgbm_trend_predictor.txt` | [config/base.py](../config/base.py) |
| Mô hình ứng viên | `LEARNING_CANDIDATE_DIR` | `models/candidates` | [config/base.py](../config/base.py) |
| Mô hình khớp, shadow | `ECONOMIC_ACTIVE_FILL_MODEL_PATH` | `models/economic_fill_shadow.txt` | [config/governance.py](../config/governance.py) |
| Sổ đăng ký shadow | đi theo mô hình khớp | `<mô hình khớp>.registry.sqlite3` | [learning/training/model_bundles.py](../learning/training/model_bundles.py) |
| Mô hình lợi nhuận, shadow | `ECONOMIC_ACTIVE_PROFIT_MODEL_PATH` | `models/economic_profit_shadow.txt` | [config/governance.py](../config/governance.py) |
| Log | `LOG_DIR`, tắt bằng `LOG_FILE_ENABLED=false` | `logs` | [utils/paths.py](../utils/paths.py) |
| Nghiên cứu danh mục | `PORTFOLIO_RESEARCH_ROOT` | `data/portfolio-research` | [utils/paths.py](../utils/paths.py) |
| Bản chụp đặc trưng | `FEATURE_STORE_DIR` | `data/feature_store` | [utils/paths.py](../utils/paths.py) |

Các lệnh trong [deploy/phase-b](../deploy/phase-b/) ghi vào thư mục bạn truyền qua `--output`, ví dụ `data/phase-b/hour-001`.

Khi chuyển dữ liệu sang chỗ mới, dừng scanner trước, chép cả `learning.db` cùng các tệp `learning.db-wal` và `learning.db-shm` nếu có, rồi mới đổi biến. Chỉ chạy một scanner trên mỗi cơ sở dữ liệu.

## Bảng SQLite

[Bảng SQLite](SQLITE_TABLES.md) liệt kê mọi bảng, mô-đun định nghĩa và các cột của bảng đó. Tài liệu đó do `python scripts/schema_map.py` sinh ra. Một test báo lỗi khi tài liệu đã cũ, hoặc khi hai mô-đun định nghĩa cùng một bảng với các cột khác nhau.

Các bản nâng cấp không đổi tên bảng hay cột đã có. Bảng mới và cột mới được thêm bằng `CREATE TABLE IF NOT EXISTS` và migration không mất dữ liệu, nên cơ sở dữ liệu cũ mở được bằng mã mới.

## Kiểm thử

`tests/conftest.py` đặt `LEARNING_DB_PATH` và `LOG_DIR` vào một thư mục tạm trước khi nạp mã dự án. Chạy pytest không ghi vào `data/learning.db` hay `logs/` thật, kể cả khi shell đã đặt các biến đó.

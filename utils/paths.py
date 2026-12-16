"""Thư mục lưu trữ cục bộ không khai báo trong config.

Cơ sở dữ liệu và mô hình khai báo trong config (LEARNING_DB_PATH,
LEARNING_ACTIVE_MODEL_PATH...). Tệp này giữ các mặc định còn lại ở một chỗ.
Đường dẫn tương đối tính từ thư mục đang chạy, như trước: dịch vụ Linux chạy
trong /var/lib/crypto-scanner và ops.service kiểm tra mọi đường dẫn ghi nằm
trong thư mục đó. Biến môi trường được đọc ở mỗi lần gọi để test đổi được.
Danh sách đầy đủ ở docs/DATA_LAYOUT.md.
"""

import os


def log_dir() -> str:
    """Log xoay vòng theo ngày của scanner và dịch vụ."""
    return os.getenv("LOG_DIR", "logs")


def portfolio_research_root() -> str:
    """Kết quả các lệnh `python -m portfolio_research`."""
    return os.getenv("PORTFOLIO_RESEARCH_ROOT", "data/portfolio-research")


def feature_store_dir() -> str:
    """Bản chụp đặc trưng của FeatureStore."""
    return os.getenv("FEATURE_STORE_DIR", "data/feature_store")

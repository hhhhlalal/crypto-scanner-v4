"""
utils/logger.py
================
Cấu hình logging tập trung bằng loguru:
  - In màu ra console (level INFO trở lên) để theo dõi khi chạy tương tác
  - Ghi file log xoay vòng theo ngày (level DEBUG trở lên) để debug/audit
    lại sau khi chạy nền dài hạn (systemd service, docker, cron...)

Dùng get_logger(__name__) ở mọi module khác để log có gắn nhãn module,
dễ lọc log khi hệ thống chạy nhiều coin song song.
"""
import os
import sys

from loguru import logger

from utils.paths import log_dir

LOG_DIR = log_dir()
LOG_FILE_ENABLED = os.getenv("LOG_FILE_ENABLED", "true").lower() == "true"
if LOG_FILE_ENABLED:
    os.makedirs(LOG_DIR, exist_ok=True)

# Xóa handler mặc định của loguru để tự cấu hình lại từ đầu, tránh log kép.
logger.remove()

logger.add(
    sys.stdout,
    level=os.getenv("LOG_LEVEL", "INFO"),
    colorize=sys.stdout.isatty(),
    format=(
        "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{extra[module]: <18}</cyan> | "
        "<level>{message}</level>"
    ),
)

if LOG_FILE_ENABLED:
    logger.add(
        os.path.join(LOG_DIR, "scanner_{time:YYYY-MM-DD}.log"),
        rotation="00:00",       # tạo file mới mỗi ngày lúc 00:00
        retention="14 days",    # tự dọn log cũ sau 14 ngày
        compression="zip",      # nén log cũ để tiết kiệm dung lượng
        level="DEBUG",
        encoding="utf-8",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {extra[module]: <18} | {message}",
    )

# Gắn giá trị mặc định cho khóa "module" để logger.add() phía trên không lỗi
# khi có nơi nào đó gọi logger gốc mà chưa bind qua get_logger().
logger.configure(extra={"module": "root"})


def get_logger(module_name: str):
    """Trả về một logger đã bind sẵn tên module, dùng ở đầu mỗi file .py:

        from utils.logger import get_logger
        log = get_logger("data_collector")
    """
    return logger.bind(module=module_name)

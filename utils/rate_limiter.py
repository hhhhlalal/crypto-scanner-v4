"""
utils/rate_limiter.py
======================
Bộ giới hạn tốc độ (rate limiter) dùng chung cho mọi lời gọi API bất đồng
bộ trong hệ thống (REST sàn giao dịch, RSS tin tức, Fear&Greed...).

Kết hợp 2 cơ chế:
  1. Semaphore giới hạn số request "đang bay" đồng thời (concurrency cap)
     -> tránh mở quá nhiều kết nối cùng lúc.
  2. Khoảng cách tối thiểu giữa 2 lần gọi liên tiếp (min-interval throttle,
     kiểu "token bucket" đơn giản) -> tránh burst traffic vượt rate-limit
     theo trọng số (weight) của sàn (vd Binance dùng hệ thống "request
     weight" per phút, không chỉ đơn thuần đếm request).

Đây là lớp bảo vệ Ở TẦNG ỨNG DỤNG, bổ sung thêm cho enableRateLimit=True
sẵn có của ccxt (chứ không thay thế), để chắc chắn không bị sàn khóa IP
khi quét đồng thời nhiều coin x nhiều timeframe x nhiều loại dữ liệu.
"""
import asyncio
import time


class AsyncRateLimiter:
    """Async context manager: `async with limiter: ...`"""

    def __init__(self, max_concurrent: int = 15, min_interval_ms: int = 50):
        if max_concurrent < 1:
            raise ValueError("max_concurrent phải >= 1")
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._min_interval = max(0.0, min_interval_ms / 1000.0)
        self._last_call_ts = 0.0
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "AsyncRateLimiter":
        await self._semaphore.acquire()
        # Đảm bảo khoảng cách tối thiểu giữa các lần "khởi hành" request,
        # ngay cả khi nhiều coroutine cùng lúc xin acquire semaphore.
        try:
            async with self._lock:
                now = time.monotonic()
                wait_for = self._last_call_ts + self._min_interval - now
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
                self._last_call_ts = time.monotonic()
        except BaseException:
            # __aexit__ is not called if cancellation happens in __aenter__.
            self._semaphore.release()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self._semaphore.release()
        return False  # không nuốt exception, để caller tự xử lý try/except

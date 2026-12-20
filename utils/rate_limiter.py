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
        self.wait_ms = 0.0
        self._last_call_ts = 0.0
        self._lock = asyncio.Lock()
        # Mốc tạm dừng dùng chung (time.monotonic). Khi sàn trả 429/418,
        # mọi request đi qua limiter này đều chờ tới mốc, không riêng
        # coroutine vừa gặp lỗi.
        self._paused_until = 0.0
        self._pause_reason = ""
        self.pause_counts = {}

    def pause(self, seconds: float, reason: str = "") -> float:
        """Dừng mọi request mới trong ``seconds`` giây; trả về số giây còn chờ.

        Chỉ kéo dài, không bao giờ rút ngắn một lần dừng đang có, nên nhiều
        coroutine cùng gặp 429 chỉ tạo một khoảng chờ (lấy max, không cộng dồn).
        """
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            return self.paused_for()
        if seconds != seconds or seconds <= 0:  # NaN hoặc không dương
            return self.paused_for()
        until = time.monotonic() + seconds
        if until > self._paused_until:
            self._paused_until = until
            self._pause_reason = str(reason or "")
            key = self._pause_reason if self._pause_reason in (
                "http_429", "http_418", "weight_soft_limit") else "other"
            self.pause_counts[key] = self.pause_counts.get(key, 0) + 1
        return self.paused_for()

    def paused_for(self) -> float:
        return max(0.0, self._paused_until - time.monotonic())

    @property
    def pause_reason(self) -> str:
        return self._pause_reason if self.paused_for() > 0 else ""

    async def wait_turn(self) -> None:
        """Chờ hết lần dừng chung và khoảng cách tối thiểu, không lấy slot.

        Dùng cho lần thử lại khi coroutine đã giữ slot của semaphore.
        """
        async with self._lock:
            while True:
                now = time.monotonic()
                wait_for = max(
                    self._paused_until - now,
                    self._last_call_ts + self._min_interval - now,
                )
                if wait_for <= 0:
                    break
                await asyncio.sleep(wait_for)
            self._last_call_ts = time.monotonic()

    async def __aenter__(self) -> "AsyncRateLimiter":
        started = time.perf_counter()
        await self._semaphore.acquire()
        # Đảm bảo khoảng cách tối thiểu giữa các lần "khởi hành" request,
        # ngay cả khi nhiều coroutine cùng lúc xin acquire semaphore.
        try:
            await self.wait_turn()
        except BaseException:
            # __aexit__ is not called if cancellation happens in __aenter__.
            self._semaphore.release()
            raise
        self.wait_ms += (time.perf_counter() - started)*1000
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self._semaphore.release()
        return False  # không nuốt exception, để caller tự xử lý try/except

"""
utils/http_backoff.py
=====================
Chính sách chờ khi sàn báo quá tải (HTTP 429) hoặc chặn IP (HTTP 418).

Module thuần (không import ccxt/aiohttp) để test được độc lập. Phần gắn vào
``DataCollector`` nằm ở ``data_collector/__init__.py``.

- 429: chờ theo header ``Retry-After``; không có thì chờ tăng dần
  ``attempt**2 + 1`` giây (có trần và jitter), rồi thử lại lệnh đọc.
- 418: IP đang bị chặn. Không thử lại; dừng mọi request tới hết thời gian
  chặn (tối thiểu ``ban_min_cooldown_seconds``).
- Header ``X-MBX-USED-WEIGHT-1M``: khi weight đã dùng trong phút hiện tại
  vượt ngưỡng mềm, tạm dừng tới đầu phút kế tiếp để không chạm 429.

Ý tưởng chờ tăng dần tham khảo cách freqtrade xử lý DDoSProtection; code
được viết mới cho dự án này.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

RATE_LIMITED = 429
IP_BANNED = 418

WEIGHT_HEADER = "x-mbx-used-weight-1m"


@dataclass(frozen=True)
class RateLimitPolicy:
    max_retries: int = 3
    backoff_max_seconds: float = 60.0
    ban_min_cooldown_seconds: float = 300.0
    # Trần chờ cho một Retry-After bất thường (vd header hỏng), tránh treo vô hạn.
    retry_after_max_seconds: float = 3600.0
    weight_soft_limit_pct: float = 80.0
    weight_limit_1m: int = 2400
    jitter_ratio: float = 0.2

    def validate(self) -> None:
        if isinstance(self.max_retries, bool) or not 0 <= int(self.max_retries) <= 10:
            raise ValueError("RATE_LIMIT_MAX_RETRIES phải trong 0..10")
        if not 1.0 <= float(self.backoff_max_seconds) <= 600.0:
            raise ValueError("RATE_LIMIT_BACKOFF_MAX_SECONDS phải trong 1..600")
        if not 30.0 <= float(self.ban_min_cooldown_seconds) <= 7200.0:
            raise ValueError("IP_BAN_MIN_COOLDOWN_SECONDS phải trong 30..7200")
        if not 10.0 <= float(self.weight_soft_limit_pct) <= 100.0:
            raise ValueError("WEIGHT_SOFT_LIMIT_PCT phải trong 10..100")
        if isinstance(self.weight_limit_1m, bool) or int(self.weight_limit_1m) < 1:
            raise ValueError("BINANCE_WEIGHT_LIMIT_1M phải >= 1")
        if not 0.0 <= float(self.jitter_ratio) <= 1.0:
            raise ValueError("jitter_ratio phải trong 0..1")


def header_value(headers: Optional[Mapping[str, Any]], name: str) -> Optional[str]:
    """Đọc header không phân biệt hoa thường; ccxt trả dict thường."""
    if not headers:
        return None
    try:
        direct = headers.get(name)
    except AttributeError:
        return None
    if direct is not None:
        return str(direct)
    wanted = name.lower()
    try:
        items = headers.items()
    except AttributeError:
        return None
    for key, value in items:
        if str(key).lower() == wanted:
            return str(value)
    return None


def parse_retry_after(headers: Optional[Mapping[str, Any]]) -> Optional[float]:
    """Retry-After dạng số giây. Dạng ngày HTTP hoặc giá trị hỏng trả None."""
    raw = header_value(headers, "retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def parse_used_weight(headers: Optional[Mapping[str, Any]]) -> Optional[int]:
    raw = header_value(headers, WEIGHT_HEADER)
    if raw is None:
        return None
    try:
        value = int(float(raw.strip()))
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def classify_status(status: Any) -> Optional[int]:
    """Trả 429 hoặc 418 nếu là mã giới hạn tốc độ; các mã khác trả None."""
    if isinstance(status, bool):
        return None
    try:
        code = int(status)
    except (TypeError, ValueError):
        return None
    return code if code in (RATE_LIMITED, IP_BANNED) else None


def backoff_seconds(
    attempt: int,
    policy: RateLimitPolicy,
    retry_after: Optional[float] = None,
    *,
    rng: Callable[[], float] = random.random,
) -> float:
    """Số giây chờ trước lần thử lại thứ ``attempt`` (bắt đầu từ 1) sau 429.

    Retry-After của sàn luôn được tôn trọng (không rút ngắn), chỉ bị chặn trên
    bởi ``retry_after_max_seconds``. Không có header thì dùng attempt**2 + 1,
    trần ``backoff_max_seconds``, cộng jitter để các coroutine không thử lại
    cùng một lúc.
    """
    if retry_after is not None:
        return min(float(retry_after), float(policy.retry_after_max_seconds))
    attempt = max(1, int(attempt))
    base = min(float(attempt * attempt + 1), float(policy.backoff_max_seconds))
    jitter = base * float(policy.jitter_ratio) * max(0.0, min(1.0, float(rng())))
    return min(base + jitter, float(policy.backoff_max_seconds))


def ban_seconds(policy: RateLimitPolicy, retry_after: Optional[float] = None) -> float:
    """Thời gian dừng mọi request sau 418, không ngắn hơn mức tối thiểu."""
    floor = float(policy.ban_min_cooldown_seconds)
    if retry_after is None:
        return floor
    return max(floor, min(float(retry_after), float(policy.retry_after_max_seconds)))


def weight_pause_seconds(
    used_weight: Optional[int], policy: RateLimitPolicy, now_epoch_s: float
) -> float:
    """Khi weight đã dùng vượt ngưỡng mềm, chờ tới đầu phút kế tiếp (+1 giây).

    Binance tính weight theo từng phút; chờ sang phút mới là cách bảo thủ
    nhất mà không cần biết weight của từng endpoint.
    """
    if used_weight is None:
        return 0.0
    threshold = float(policy.weight_limit_1m) * float(policy.weight_soft_limit_pct) / 100.0
    if used_weight < threshold:
        return 0.0
    into_minute = float(now_epoch_s) % 60.0
    return max(1.0, 60.0 - into_minute + 1.0)


_READ_PREFIXES = ("fetch", "load_markets")


def is_read_method(method: Any) -> bool:
    """Chỉ lệnh đọc công khai mới được tự thử lại."""
    name = str(getattr(method, "__name__", "") or "")
    return name.startswith(_READ_PREFIXES)

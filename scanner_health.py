"""
scanner_health.py
==================
Theo dõi SỨC KHOẺ VẬN HÀNH của vòng lặp scanner chính (main.py:run_forever) —
KHÔNG liên quan đến chất lượng tín hiệu/signal, thuần về "tiến trình còn sống
và hoạt động bình thường hay không". Tách khỏi scanner_core.py vì đây là mối
quan tâm operational (giống notifier.py), không phải logic sinh tín hiệu.

Vấn đề trước khi có module này: nếu scanner lỗi liên tục nhiều chu kỳ, bị
exchange rate-limit/chặn IP kéo dài, hoặc gửi thông báo thất bại liên tiếp,
hệ thống chỉ ghi log — không ai được cảnh báo chủ động. Vận hành 24/7 không
người canh dễ gặp tình huống bot "chết âm thầm" mà không ai biết.

Thiết kế:
  - `ScannerHealthMonitor` CHỈ quyết định — KHÔNG tự gửi thông báo. Việc gửi
    (I/O, phụ thuộc ntfy/network) do caller (main.py) chủ động thực hiện dựa
    trên `HealthDecision` trả về. Nhờ vậy toàn bộ logic ở đây test được
    bằng đồng hồ giả lập, không cần network/DB — đúng nguyên tắc tách logic
    thuần khỏi side-effect đã dùng xuyên suốt dự án (vd learning/*_lab.py).
  - Heartbeat và cảnh báo lỗi là hai cơ chế ĐỘC LẬP: heartbeat để phân biệt
    "im lặng vì thị trường không có gì" với "im lặng vì scanner đã chết";
    cảnh báo lỗi để biết ngay khi có vấn đề thay vì chờ heartbeat định kỳ.
  - `failure_alert_cooldown_seconds` áp dụng cho CẢ HAI loại cảnh báo lỗi
    (chu kỳ quét và gửi thông báo) dùng chung một mốc thời gian, để tránh
    trường hợp cả hai cùng lỗi liên tục thì người vận hành nhận 2 luồng
    cảnh báo dồn dập cùng lúc thay vì một bức tranh gộp.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class HealthDecision:
    """Quyết định của một lần observe: cần gửi cảnh báo/heartbeat gì không.

    Caller (main.py) đọc các cờ `send_*` để quyết định I/O; các trường còn
    lại chỉ để đưa vào nội dung thông báo/log cho có ngữ cảnh.
    """

    send_failure_alert: bool = False
    send_notify_failure_alert: bool = False
    send_recovery_notice: bool = False
    send_heartbeat: bool = False
    consecutive_cycle_failures: int = 0
    consecutive_notify_failures: int = 0


@dataclass
class ScannerHealthMonitor:
    """Theo dõi trạng thái sống của vòng lặp scanner chính.

    Gọi `observe_cycle(...)` đúng một lần sau MỖI chu kỳ quét (dù thành công
    hay lỗi) để cập nhật bộ đếm và nhận quyết định cần cảnh báo gì.
    """

    max_consecutive_failures: int
    failure_alert_cooldown_seconds: float
    heartbeat_interval_seconds: float
    enabled: bool = True
    _now: Callable[[], float] = field(default=time.monotonic, repr=False)

    def __post_init__(self) -> None:
        if self.max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures phải >= 1")
        if self.failure_alert_cooldown_seconds < 0:
            raise ValueError("failure_alert_cooldown_seconds phải >= 0")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds phải > 0")
        self._consecutive_cycle_failures = 0
        self._consecutive_notify_failures = 0
        self._last_failure_alert_at: Optional[float] = None
        # Đặt mốc heartbeat NGAY từ lúc khởi tạo (không phải None) để không
        # bắn heartbeat ngay ở chu kỳ đầu tiên — chu kỳ đầu đã có báo cáo
        # đầy đủ riêng (xem main.py: "1 • Tin tức thị trường"), heartbeat chỉ
        # có ý nghĩa sau khi đã chạy một thời gian.
        self._last_heartbeat_at: float = self._now()
        self._was_failing = False

    @classmethod
    def from_config(cls, config, *, now: Optional[Callable[[], float]] = None) -> "ScannerHealthMonitor":
        """Tạo monitor từ `config.ScannerHealthConfig` (đã validate)."""
        config.validate()
        kwargs = dict(
            max_consecutive_failures=config.max_consecutive_failures,
            failure_alert_cooldown_seconds=config.failure_alert_cooldown_seconds,
            heartbeat_interval_seconds=config.heartbeat_interval_seconds,
            enabled=config.enabled,
        )
        if now is not None:
            kwargs["_now"] = now
        return cls(**kwargs)

    def observe_cycle(
        self, *, cycle_ok: bool, notify_ok: Optional[bool] = None
    ) -> HealthDecision:
        """Cập nhật bộ đếm sau một chu kỳ và trả về quyết định cảnh báo.

        `cycle_ok`: chu kỳ quét (scanner.run_cycle) có hoàn tất không lỗi
        không lường trước hay không.
        `notify_ok`: True/False nếu có thử gửi thông báo ntfy trong chu kỳ
        này; `None` nếu ntfy đang tắt hoặc không áp dụng — không tính vào
        bộ đếm (tắt thông báo là lựa chọn của người dùng, không phải lỗi).
        """
        decision = HealthDecision()
        if not self.enabled:
            return decision

        now = self._now()

        if cycle_ok:
            if self._was_failing:
                decision.send_recovery_notice = True
                self._was_failing = False
            self._consecutive_cycle_failures = 0
        else:
            self._consecutive_cycle_failures += 1

        if notify_ok is True:
            self._consecutive_notify_failures = 0
        elif notify_ok is False:
            self._consecutive_notify_failures += 1

        decision.consecutive_cycle_failures = self._consecutive_cycle_failures
        decision.consecutive_notify_failures = self._consecutive_notify_failures

        cooldown_elapsed = (
            self._last_failure_alert_at is None
            or (now - self._last_failure_alert_at) >= self.failure_alert_cooldown_seconds
        )

        if (
            self._consecutive_cycle_failures >= self.max_consecutive_failures
            and cooldown_elapsed
        ):
            decision.send_failure_alert = True
            self._last_failure_alert_at = now
            self._was_failing = True
        elif (
            self._consecutive_notify_failures >= self.max_consecutive_failures
            and cooldown_elapsed
        ):
            # elif (không phải if riêng): tránh gửi 2 cảnh báo lỗi cùng lúc
            # trong 1 chu kỳ khi cả quét lẫn gửi thông báo đều đang lỗi —
            # một cảnh báo gộp đủ để người vận hành biết cần đi xem log.
            decision.send_notify_failure_alert = True
            self._last_failure_alert_at = now

        due_for_heartbeat = (
            now - self._last_heartbeat_at
        ) >= self.heartbeat_interval_seconds
        if due_for_heartbeat and not decision.send_failure_alert and not decision.send_notify_failure_alert:
            decision.send_heartbeat = True
            self._last_heartbeat_at = now

        return decision

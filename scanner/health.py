"""
scanner/health.py
==================
Theo dõi SỨC KHOẺ VẬN HÀNH của vòng lặp scanner chính (main.py:run_forever) —
KHÔNG liên quan đến chất lượng tín hiệu/signal, thuần về "tiến trình còn sống
và hoạt động bình thường hay không". Tách khỏi scanner/core.py vì đây là mối
quan tâm operational (giống notifier/__init__.py), không phải logic sinh tín hiệu.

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
import math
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
    send_rate_limit_alert: bool = False
    send_report_failure_alert: bool = False
    send_stale_alert: bool = False
    degraded: bool = False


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
    rate_limit_after_seconds: float = 300
    rate_limit_quiet_seconds: float = 180
    report_failure_after_seconds: float = 600
    stale_after_seconds: float = 900
    _now: Callable[[], float] = field(default=time.monotonic, repr=False)

    def __post_init__(self) -> None:
        if self.max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures phải >= 1")
        if self.failure_alert_cooldown_seconds < 0:
            raise ValueError("failure_alert_cooldown_seconds phải >= 0")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds phải > 0")
        durations = (self.failure_alert_cooldown_seconds, self.heartbeat_interval_seconds,
                     self.rate_limit_after_seconds, self.rate_limit_quiet_seconds,
                     self.report_failure_after_seconds, self.stale_after_seconds)
        if any(not math.isfinite(v) for v in durations) or any(v <= 0 for v in durations[1:]):
            raise ValueError("Health windows must be finite and positive")
        self._started_at = self._now()
        self._last_cycle_at = self._started_at
        self._rate_first = None
        self._rate_last = None
        self._rate_count = 0
        self._deliveries = {}
        self._recovery_pending = False
        self._retry_at = None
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
            rate_limit_after_seconds=config.rate_limit_after_seconds,
            rate_limit_quiet_seconds=config.rate_limit_quiet_seconds,
            report_failure_after_seconds=config.report_failure_after_seconds,
            stale_after_seconds=config.stale_after_seconds,
        )
        if now is not None:
            kwargs["_now"] = now
        return cls(**kwargs)

    def observe_cycle(
        self, *, cycle_ok: bool, notify_ok: Optional[bool] = None, decide: bool = True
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

        self._last_cycle_at = self._now()

        if cycle_ok:
            if self._was_failing:
                self._recovery_pending = True
                self._was_failing = False
            self._consecutive_cycle_failures = 0
        else:
            self._consecutive_cycle_failures += 1

        if notify_ok is True:
            self._consecutive_notify_failures = 0
        elif notify_ok is False:
            self._consecutive_notify_failures += 1

        return self.poll() if decide else decision

    def record_http_status(self, status):
        if not self.enabled or status not in (418, 429):
            return
        now = self._now()
        if self._rate_last is None or now-self._rate_last > self.rate_limit_quiet_seconds:
            self._rate_first, self._rate_count = now, 0
        self._rate_last = now
        self._rate_count += 1

    def delivery_started(self, kind):
        now = self._now()
        if self.enabled:
            state = self._deliveries.setdefault(kind, {'pending': {}, 'failed': None})
            token = object()
            state['pending'][token] = now
            return token
        return None

    def delivery_finished(self, kind, token, success):
        if not self.enabled or token is None:
            return
        state = self._deliveries[kind]
        started = state['pending'].pop(token)
        if success:
            state['failed'] = None
        elif state['failed'] is None:
            state['failed'] = started

    def health_delivery_finished(self, success):
        # A successful heartbeat is not proof of delivery of a failed report.
        self._retry_at = None if success else self._now()+self.failure_alert_cooldown_seconds

    def poll(self):
        """Decide on wall-independent deadlines even when the scan is awaiting I/O."""
        decision = HealthDecision()
        if not self.enabled:
            return decision
        now = self._now()
        decision.consecutive_cycle_failures = self._consecutive_cycle_failures
        decision.consecutive_notify_failures = self._consecutive_notify_failures
        decision.send_recovery_notice = self._recovery_pending
        self._recovery_pending = False
        rate_active = self._rate_last is not None and now-self._rate_last <= self.rate_limit_quiet_seconds
        rate_due = (rate_active and self._rate_count >= 2
                    and now-self._rate_first >= self.rate_limit_after_seconds)
        stale = now-self._last_cycle_at >= self.stale_after_seconds
        unresolved = []
        for state in self._deliveries.values():
            unresolved.extend(state['pending'].values())
            if state['failed'] is not None:
                unresolved.append(state['failed'])
        report_due = bool(unresolved) and now-min(unresolved) >= self.report_failure_after_seconds
        decision.degraded = bool(self._consecutive_cycle_failures or self._consecutive_notify_failures
                                 or rate_active or stale or report_due
                                 or any(s['failed'] is not None for s in self._deliveries.values()))
        cooldown_elapsed = (self._last_failure_alert_at is None
                            or now-self._last_failure_alert_at >= self.failure_alert_cooldown_seconds)
        if cooldown_elapsed:
            decision.send_failure_alert = self._consecutive_cycle_failures >= self.max_consecutive_failures
            decision.send_notify_failure_alert = (not decision.send_failure_alert
                and self._consecutive_notify_failures >= self.max_consecutive_failures)
            decision.send_rate_limit_alert = bool(rate_due)
            decision.send_report_failure_alert = bool(report_due)
            decision.send_stale_alert = stale
        any_alert = any((decision.send_failure_alert, decision.send_notify_failure_alert,
                         decision.send_rate_limit_alert, decision.send_report_failure_alert,
                         decision.send_stale_alert))
        if any_alert:
            self._last_failure_alert_at = now
            if decision.send_failure_alert:
                self._was_failing = True
        due_for_heartbeat = now-self._last_heartbeat_at >= self.heartbeat_interval_seconds
        retry = self._retry_at is not None and now >= self._retry_at
        if (due_for_heartbeat or retry) and not any_alert:
            decision.send_heartbeat = True
            self._last_heartbeat_at = now
        if any_alert or decision.send_heartbeat:
            self._retry_at = None
        return decision

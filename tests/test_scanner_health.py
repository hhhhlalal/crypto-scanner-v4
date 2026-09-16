import unittest

from scanner_health import HealthDecision, ScannerHealthMonitor


class _FakeClock:
    """Đồng hồ giả lập điều khiển được — tránh test phụ thuộc thời gian thật."""

    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _monitor(clock: _FakeClock, **overrides) -> ScannerHealthMonitor:
    kwargs = dict(
        max_consecutive_failures=3,
        failure_alert_cooldown_seconds=1800,
        heartbeat_interval_seconds=3600,
        enabled=True,
        _now=clock,
    )
    kwargs.update(overrides)
    return ScannerHealthMonitor(**kwargs)


class ScannerHealthMonitorTests(unittest.TestCase):
    def test_disabled_monitor_never_alerts(self):
        clock = _FakeClock()
        monitor = _monitor(clock, enabled=False)
        for _ in range(10):
            decision = monitor.observe_cycle(cycle_ok=False)
            self.assertEqual(decision, HealthDecision())

    def test_no_alert_below_failure_threshold(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=3)
        d1 = monitor.observe_cycle(cycle_ok=False)
        d2 = monitor.observe_cycle(cycle_ok=False)
        self.assertFalse(d1.send_failure_alert)
        self.assertFalse(d2.send_failure_alert)
        self.assertEqual(d2.consecutive_cycle_failures, 2)

    def test_alert_fires_exactly_at_threshold(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=3)
        monitor.observe_cycle(cycle_ok=False)
        monitor.observe_cycle(cycle_ok=False)
        decision = monitor.observe_cycle(cycle_ok=False)
        self.assertTrue(decision.send_failure_alert)
        self.assertEqual(decision.consecutive_cycle_failures, 3)

    def test_success_resets_failure_counter(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=3)
        monitor.observe_cycle(cycle_ok=False)
        monitor.observe_cycle(cycle_ok=False)
        monitor.observe_cycle(cycle_ok=True)
        decision = monitor.observe_cycle(cycle_ok=False)
        self.assertEqual(decision.consecutive_cycle_failures, 1)
        self.assertFalse(decision.send_failure_alert)

    def test_recovery_notice_only_after_a_real_failure_streak(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=2)
        # Chưa từng lỗi tới ngưỡng -> hồi phục không có ý nghĩa, không báo.
        self.assertFalse(monitor.observe_cycle(cycle_ok=True).send_recovery_notice)

        monitor.observe_cycle(cycle_ok=False)
        alert = monitor.observe_cycle(cycle_ok=False)
        self.assertTrue(alert.send_failure_alert)

        recovery = monitor.observe_cycle(cycle_ok=True)
        self.assertTrue(recovery.send_recovery_notice)
        # Chỉ báo hồi phục đúng 1 lần, không lặp lại ở các chu kỳ ok tiếp theo.
        self.assertFalse(monitor.observe_cycle(cycle_ok=True).send_recovery_notice)

    def test_cooldown_suppresses_repeated_alerts_until_elapsed(self):
        clock = _FakeClock()
        monitor = _monitor(
            clock, max_consecutive_failures=1, failure_alert_cooldown_seconds=100
        )
        first = monitor.observe_cycle(cycle_ok=False)
        self.assertTrue(first.send_failure_alert)

        clock.advance(50)  # còn trong cooldown
        second = monitor.observe_cycle(cycle_ok=False)
        self.assertFalse(second.send_failure_alert)

        clock.advance(51)  # tổng 101s -> đã qua cooldown
        third = monitor.observe_cycle(cycle_ok=False)
        self.assertTrue(third.send_failure_alert)

    def test_notify_failures_tracked_independently_of_cycle_failures(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=2)
        monitor.observe_cycle(cycle_ok=True, notify_ok=False)
        decision = monitor.observe_cycle(cycle_ok=True, notify_ok=False)
        self.assertTrue(decision.send_notify_failure_alert)
        self.assertFalse(decision.send_failure_alert)
        self.assertEqual(decision.consecutive_notify_failures, 2)
        self.assertEqual(decision.consecutive_cycle_failures, 0)

    def test_notify_ok_none_does_not_affect_counter(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=2)
        monitor.observe_cycle(cycle_ok=True, notify_ok=False)
        # notify_ok=None (vd ntfy đang tắt) -> không reset, không cộng thêm.
        decision = monitor.observe_cycle(cycle_ok=True, notify_ok=None)
        self.assertEqual(decision.consecutive_notify_failures, 1)

    def test_both_failing_sends_single_combined_alert_not_two(self):
        clock = _FakeClock()
        monitor = _monitor(clock, max_consecutive_failures=1)
        decision = monitor.observe_cycle(cycle_ok=False, notify_ok=False)
        self.assertTrue(decision.send_failure_alert)
        self.assertFalse(decision.send_notify_failure_alert)

    def test_heartbeat_fires_after_interval_not_on_first_cycle(self):
        clock = _FakeClock()
        monitor = _monitor(clock, heartbeat_interval_seconds=1000)
        immediate = monitor.observe_cycle(cycle_ok=True)
        self.assertFalse(immediate.send_heartbeat)

        clock.advance(999)
        still_early = monitor.observe_cycle(cycle_ok=True)
        self.assertFalse(still_early.send_heartbeat)

        clock.advance(2)
        due = monitor.observe_cycle(cycle_ok=True)
        self.assertTrue(due.send_heartbeat)

    def test_heartbeat_suppressed_same_cycle_as_failure_alert(self):
        clock = _FakeClock()
        monitor = _monitor(
            clock, max_consecutive_failures=1, heartbeat_interval_seconds=10
        )
        clock.advance(10)
        decision = monitor.observe_cycle(cycle_ok=False)
        self.assertTrue(decision.send_failure_alert)
        self.assertFalse(decision.send_heartbeat)

    def test_invalid_config_rejected(self):
        clock = _FakeClock()
        with self.assertRaises(ValueError):
            _monitor(clock, max_consecutive_failures=0)
        with self.assertRaises(ValueError):
            _monitor(clock, heartbeat_interval_seconds=0)
        with self.assertRaises(ValueError):
            _monitor(clock, failure_alert_cooldown_seconds=-1)

    def test_from_config_uses_scanner_health_config_values(self):
        from dataclasses import replace

        from config import SCANNER_HEALTH

        cfg = replace(
            SCANNER_HEALTH,
            max_consecutive_failures=5,
            failure_alert_cooldown_seconds=60,
            heartbeat_interval_seconds=300,
        )
        clock = _FakeClock()
        monitor = ScannerHealthMonitor.from_config(cfg, now=clock)
        for _ in range(4):
            decision = monitor.observe_cycle(cycle_ok=False)
            self.assertFalse(decision.send_failure_alert)
        self.assertTrue(monitor.observe_cycle(cycle_ok=False).send_failure_alert)


if __name__ == "__main__":
    unittest.main()

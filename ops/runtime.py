"""Linux service lease and atomic progress snapshots, independent of SQLite."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

_session = None


def process_identity(pid):
    """Boot ID + process start ticks reject stale snapshots and reused PIDs."""
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return {
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "start_ticks": stat[19],
    }


class RuntimeSession:
    def __init__(self, directory, version):
        self.directory = Path(directory)
        self.version = version
        self.lock = None
        self.state = {}
        self.write_failed = False

    def __enter__(self):
        import fcntl  # Deployment runner is Linux-only; normal main.py is portable.
        global _session
        if _session is not None:
            raise RuntimeError("A runtime session is already active")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = (self.directory / "scanner.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.state = {
                "schema": 1, "version": self.version, "pid": os.getpid(),
                "identity": process_identity(os.getpid()), "phase": "starting",
                "started_monotonic": time.monotonic(), "last_success_monotonic": None,
                "last_cycle_ok": None, "cycles": 0,
            }
            self._write()
        except BaseException:
            self.lock.close()
            raise
        _session = self
        return self

    def _write(self):
        self.state["updated_at_ms"] = time.time_ns() // 1_000_000
        # Same-directory rename keeps readers from seeing partial JSON.
        fd, name = tempfile.mkstemp(prefix=".status-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(self.state, stream, allow_nan=False)
            os.replace(name, self.directory / "status.json")
        finally:
            Path(name).unlink(missing_ok=True)

    def record(self, event, ok=None):
        self.state["phase"] = event
        if event == "waiting":
            self.state["cycles"] += 1
            self.state["last_cycle_ok"] = bool(ok)
            if ok:
                self.state["last_success_monotonic"] = time.monotonic()
        try:
            self._write()
            self.write_failed = False
        except OSError:
            # Operational telemetry must not abort market processing.
            if not self.write_failed:
                print("Runtime status write failed; check disk/permissions", file=sys.stderr)
            self.write_failed = True

    def __exit__(self, exc_type, exc, tb):
        global _session
        try:
            self.record("failed" if exc_type else "stopped")
        finally:
            _session = None
            self.lock.close()  # Never unlink the lock inode while other launchers wait.


def record_cycle(event, ok=None):
    if _session is not None:
        _session.record(event, ok)


def inspect_status(directory, stale_seconds=900, startup_seconds=900):
    """Exit 0=recent successful scan; 1=starting; 2=unhealthy/unknown."""
    if any(not math.isfinite(x) or x <= 0 for x in (stale_seconds, startup_seconds)):
        raise ValueError("Health thresholds must be finite and positive")
    try:
        path = Path(directory) / "status.json"
        if path.stat().st_size > 65536:
            raise ValueError("Oversized status")
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["schema"] != 1 or type(state["pid"]) is not int or state["pid"] <= 0:
            raise ValueError("Invalid status schema/pid")
        if state["identity"] != process_identity(state["pid"]):
            return {"status": "unhealthy", "reason": "process_identity_changed"}, 2
        if state["phase"] not in {"starting", "scanning", "waiting"}:
            return {"status": "unhealthy", "reason": "process_stopped"}, 2
        now = time.monotonic()
        started = state["started_monotonic"]
        success = state["last_success_monotonic"]
        for value in (started, success):
            if value is not None and (type(value) not in (float, int)
                                      or not math.isfinite(value) or value < 0 or value > now):
                raise ValueError("Invalid monotonic timestamp")
        if started is None or (success is not None and success < started):
            raise ValueError("Invalid timestamp order")
        result = {
            "pid": state["pid"], "version": state["version"], "phase": state["phase"],
            "uptime_seconds": round(now - started, 1),
            "last_success_age_seconds": None if success is None else round(now - success, 1),
        }
        if success is None:
            starting = now - started <= startup_seconds and state["last_cycle_ok"] is None
            result.update(status="starting" if starting else "unhealthy", reason="no_successful_cycle")
            return result, 1 if starting else 2
        healthy = now - success <= stale_seconds and state["last_cycle_ok"] is True
        result.update(status="healthy" if healthy else "unhealthy",
                      reason="recent_successful_cycle" if healthy else "failed_or_stale_cycle")
        return result, 0 if healthy else 2
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return {"status": "unknown", "reason": "missing_invalid_or_dead_process"}, 2

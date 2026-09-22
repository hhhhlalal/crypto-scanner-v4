"""Operational failures: real Linux locks/process identity, no network or user DB."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ops.runtime import RuntimeSession, inspect_status, record_cycle

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "Linux deployment contract")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)

    def test_start_success_failure_recovery_stop(self):
        with RuntimeSession(self.path, "test"):
            self.assertEqual(inspect_status(self.path)[1], 1)
            record_cycle("scanning")
            record_cycle("waiting", True)
            self.assertEqual(inspect_status(self.path)[1], 0)
            record_cycle("waiting", False)
            self.assertEqual(inspect_status(self.path)[1], 2)
            record_cycle("waiting", True)
            self.assertEqual(inspect_status(self.path)[1], 0)
        self.assertEqual(inspect_status(self.path)[1], 2)

    def test_stale_success_and_hung_startup(self):
        with RuntimeSession(self.path, "test") as session:
            started = session.state["started_monotonic"]
            with patch("ops.runtime.time.monotonic", return_value=started + 1000):
                self.assertEqual(inspect_status(self.path)[1], 2)
            record_cycle("waiting", True)
            success = session.state["last_success_monotonic"]
            record_cycle("scanning")
            with patch("ops.runtime.time.monotonic", return_value=success + 1000):
                self.assertEqual(inspect_status(self.path)[1], 2)

    def test_other_process_cannot_acquire_lease(self):
        code = "from ops.runtime import RuntimeSession; import sys; RuntimeSession(sys.argv[1], 'other').__enter__()"
        with RuntimeSession(self.path, "test"):
            result = subprocess.run([sys.executable, "-c", code, str(self.path)],
                                    cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("BlockingIOError", result.stderr)
        with RuntimeSession(self.path, "restart"):
            self.assertEqual(inspect_status(self.path)[0]["version"], "restart")

    def test_sigkill_releases_lock_but_never_leaves_healthy_state(self):
        code = ("from ops.runtime import RuntimeSession,record_cycle; import sys,time; "
                "session=RuntimeSession(sys.argv[1],'child'); session.__enter__(); "
                "record_cycle('waiting',True); print('ready',flush=True); time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code, str(self.path)], cwd=ROOT,
                                 stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            self.assertEqual(inspect_status(self.path)[1], 0)
            child.kill()
            child.wait(timeout=5)
            self.assertEqual(inspect_status(self.path)[1], 2)
            with RuntimeSession(self.path, "new"):
                self.assertEqual(inspect_status(self.path)[1], 1)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdout.close()

    def test_reused_pid_and_invalid_metadata_fail_closed(self):
        with RuntimeSession(self.path, "test") as session:
            record_cycle("waiting", True)
            session.state["identity"]["start_ticks"] = "wrong"
            session._write()
            self.assertEqual(inspect_status(self.path)[1], 2)
        for value in ("{", "null", "[]", '{"schema":1,"pid":true}', "x" * 70000):
            (self.path / "status.json").write_text(value)
            self.assertEqual(inspect_status(self.path)[1], 2)

    def test_future_timestamp_and_invalid_threshold_rejected(self):
        with RuntimeSession(self.path, "test") as session:
            record_cycle("waiting", True)
            session.state["last_success_monotonic"] += 10000
            session._write()
            self.assertEqual(inspect_status(self.path)[1], 2)
        for value in (float("nan"), float("inf"), -1, 0):
            with self.assertRaises(ValueError):
                inspect_status(self.path, stale_seconds=value)

    def test_telemetry_write_failure_does_not_break_scanner(self):
        with RuntimeSession(self.path, "test") as session:
            before = (self.path / "status.json").read_text()
            with patch("ops.runtime.os.replace", side_effect=OSError("disk full")):
                with contextlib.redirect_stderr(io.StringIO()):
                    record_cycle("waiting", True)
            self.assertTrue(session.write_failed)
            self.assertEqual((self.path / "status.json").read_text(), before)
            self.assertEqual(list(self.path.glob(".status-*")), [])
            record_cycle("waiting", True)
            self.assertFalse(session.write_failed)

    def test_failed_startup_does_not_keep_lock(self):
        with patch("ops.runtime.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                with RuntimeSession(self.path, "test"):
                    pass
        with RuntimeSession(self.path, "test"):
            pass

    def test_status_cli_is_read_only_and_needs_no_environment_file(self):
        with RuntimeSession(self.path, "test"):
            record_cycle("waiting", True)
            result = subprocess.run([sys.executable, str(ROOT / "ops/service.py"), "status",
                                     "--runtime-dir", str(self.path), "--env-file", "/does/not/exist"],
                                    cwd=self.path, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "healthy")
            self.assertFalse((self.path / "data").exists())


class ServiceEnvironmentTests(unittest.TestCase):
    def test_explicit_env_is_literal_and_does_not_load_working_directory_dotenv(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "scanner.env").write_text("LOG_LEVEL=WARNING\nNTFY_TOPIC=${HOME}\n")
            (path / ".env").write_text("LEARNING_MODE=invalid\n")
            code = ("from ops.service import prepare_environment; import os,sys; "
                    "prepare_environment(sys.argv[1],sys.argv[2]); import config; "
                    "assert os.environ['NTFY_TOPIC']=='${HOME}'; "
                    "assert config.LEARNING.mode!='invalid'")
            result = subprocess.run([sys.executable, "-c", code, str(path / "scanner.env"), folder],
                                    cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_logging_can_be_disabled_without_creating_logs_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, LOG_FILE_ENABLED="false", LOG_DIR=str(Path(folder) / "absent"))
            result = subprocess.run([sys.executable, "-c", "from utils.logger import get_logger; get_logger('test').info('ok')"],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((Path(folder) / "absent").exists())

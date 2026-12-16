"""Mục 2.2 (Phase 2): `learning_cli.py status` giờ gộp thêm 12 subsystem
trước đây chỉ xem được qua các lệnh `*-status` riêng lẻ (active-learning,
drift, feedback, forward-trial, learning-efficacy, macro-correlation,
model-governance, paper-repair, policy, session-breakout-lab, execution-lab,
meta-label). Test này xác nhận lệnh chạy được thật (subprocess, không mock)
trên một DB HOÀN TOÀN RỖNG mà không crash — đây là tình huống dễ vỡ nhất
(cài đặt mới, chưa có bảng/dữ liệu nào).

Không test lại NỘI DUNG chi tiết của từng subsystem (đã có test riêng ở
tests/test_<subsystem>.py) - chỉ test rằng việc GỘP CHÚNG LẠI không tự
sinh lỗi mới, và mỗi phần tử đều có mặt trong kết quả.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_AGGREGATED_SECTIONS = (
    # Đã có từ trước mục 2.2 (không đụng tới, chỉ liệt kê để test đầy đủ):
    "paper_tracker", "economic_shadow", "entry_policy_lab", "outcome_factory",
    "regime_evaluation",
    # Mới thêm ở mục 2.2:
    "feedback", "active_learning", "drift", "forward_trial",
    "learning_efficacy", "macro_correlation", "model_governance",
    "paper_repair", "policy_governance", "session_breakout_lab",
    "execution_lab", "meta_label",
)


class LearningCliStatusOverviewTests(unittest.TestCase):
    def _run_status(self, db_path: str) -> dict:
        result = subprocess.run(
            [sys.executable, str(ROOT / "learning_cli.py"), "status"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            env={**_clean_env(), "LEARNING_DB_PATH": db_path},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_fresh_empty_database_never_crashes_and_has_every_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._run_status(str(Path(tmp) / "learning.db"))
        for section in EXPECTED_AGGREGATED_SECTIONS:
            with self.subTest(section=section):
                self.assertIn(section, payload)

    def test_no_section_silently_swallowed_into_a_caught_error(self):
        # _safe() trong learning/cli/status.py bắt Exception để 1 subsystem lỗi
        # không làm sập cả status - nhưng trên DB rỗng, KHÔNG subsystem nào
        # trong số mới thêm được PHÉP thực sự rơi vào except đó (nếu có,
        # nghĩa là subsystem đó đang có bug thật trên DB rỗng, không phải
        # chỉ là "chưa có dữ liệu").
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._run_status(str(Path(tmp) / "learning.db"))
        newly_added = (
            "feedback", "active_learning", "drift", "forward_trial",
            "learning_efficacy", "macro_correlation", "model_governance",
            "paper_repair", "policy_governance", "session_breakout_lab",
            "execution_lab", "meta_label",
        )
        for section in newly_added:
            value = payload[section]
            if isinstance(value, dict):
                with self.subTest(section=section):
                    self.assertNotEqual(value.get("status"), "error", value)


def _clean_env() -> dict:
    import os
    return dict(os.environ)


if __name__ == "__main__":
    unittest.main()

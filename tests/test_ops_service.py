"""
tests/test_ops_service.py
=========================
Unit tests for cross-platform ops/service.py manager.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from ops.service import main


class OpsServiceTests(unittest.TestCase):

    def test_status_cli_outputs_valid_json(self):
        result = subprocess.run(
            [sys.executable, "ops/service.py", "status"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        data = json.loads(result.stdout.strip())
        self.assertIn("status", data)
        self.assertIn("version", data)
        self.assertIn("platform", data)
        self.assertIn("database", data)

    @patch("ops.service.launch_web")
    def test_web_action_dispatches_to_launch_web(self, mock_web):
        mock_web.return_value = 0
        code = main(["web"])
        self.assertEqual(code, 0)
        mock_web.assert_called_once()

    @patch("ops.service.launch_board")
    def test_board_action_dispatches_to_launch_board(self, mock_board):
        mock_board.return_value = 0
        code = main(["board"])
        self.assertEqual(code, 0)
        mock_board.assert_called_once()

    @patch("ops.service.launch_account")
    def test_account_action_dispatches_to_launch_account(self, mock_account):
        mock_account.return_value = 0
        code = main(["account"])
        self.assertEqual(code, 0)
        mock_account.assert_called_once()

    @patch("ops.service.launch_scanner")
    def test_scanner_action_dispatches_to_launch_scanner(self, mock_scanner):
        mock_scanner.return_value = 0
        code = main(["scanner"])
        self.assertEqual(code, 0)
        mock_scanner.assert_called_once()

    def test_ops_service_file_under_600_lines(self):
        service_file = Path(__file__).resolve().parents[1] / "ops" / "service.py"
        lines = len(service_file.read_text(encoding="utf-8").splitlines())
        self.assertLess(lines, 600)


if __name__ == "__main__":
    unittest.main()

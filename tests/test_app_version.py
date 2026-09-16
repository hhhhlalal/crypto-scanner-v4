import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app_version import APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


class AppVersionTests(unittest.TestCase):
    def test_cli_and_version_file_match_from_another_working_directory(self):
        expected = (ROOT / "VERSION.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, str(ROOT / "learning_cli.py"), "--version"],
                cwd=directory,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, expected)
            self.assertEqual(APP_VERSION + "\n", expected)
            self.assertFalse(list(Path(directory).rglob("*.db")))

    def test_main_py_version_flag_matches_version_file(self):
        # main.py --version dùng đường early-exit riêng (đứng TRƯỚC import
        # aiohttp/ccxt để chạy được cả khi chưa cài dependency) thay vì qua
        # argparse như learning_cli.py. Đường early-exit này từng có tiền
        # tố "Crypto Scanner " thừa, khác VERSION.txt - test khoá lại để
        # không tái diễn. (main.py cũng sửa action="version" của argparse
        # cho nhất quán, dù nhánh đó không thể chạm tới khi "--version" đã
        # bị early-exit chặn trước - xem khối if ở đầu main.py.)
        expected = (ROOT / "VERSION.txt").read_text(encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "--version"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(APP_VERSION + "\n", expected)

    def test_only_version_file_needs_to_change_for_a_new_release(self):
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory) / "app_version.py"
            version_file = Path(directory) / "VERSION.txt"
            shutil.copyfile(ROOT / "app_version.py", module)
            for version in ("9.0.0-alpha.fixture-one", "9.0.0-alpha.fixture-two"):
                version_file.write_text(version + "\n", encoding="utf-8")
                with self.subTest(version=version):
                    self.assertEqual(runpy.run_path(str(module))["APP_VERSION"], version)

    def test_empty_or_old_multiline_version_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory) / "app_version.py"
            version_file = Path(directory) / "VERSION.txt"
            shutil.copyfile(ROOT / "app_version.py", module)
            for invalid in ("", "\n", "Crypto Scanner 4.0.0-alpha.17\n", "4.0.0-alpha.20\nInstructions\n"):
                version_file.write_text(invalid, encoding="utf-8")
                with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "VERSION.txt"):
                    runpy.run_path(str(module))


if __name__ == "__main__":
    unittest.main()

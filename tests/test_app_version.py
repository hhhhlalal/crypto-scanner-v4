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

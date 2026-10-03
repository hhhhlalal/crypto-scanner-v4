"""test_smoke_cli.py
==================
Smoke tests verifying core CLI entry points, environment validation, and version consistency.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Entry points must agree with the release manifest across version bumps.
EXPECTED_VERSION = (ROOT / "VERSION.txt").read_text(encoding="utf-8").strip()


def test_check_environment_script_passes():
    """Verify check_environment.py executes successfully with code 0."""
    result = subprocess.run(
        [sys.executable, "check_environment.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, f"check_environment failed:\n{result.stderr}\n{result.stdout}"
    assert "Môi trường đủ dependency để chạy scanner." in result.stdout


def test_main_cli_version_flag():
    """Verify python main.py --version prints expected version and exits with code 0."""
    result = subprocess.run(
        [sys.executable, "main.py", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert result.returncode == 0, f"main.py --version failed:\n{result.stderr}"
    assert result.stdout.strip() == EXPECTED_VERSION


def test_learning_cli_version_flag():
    """Verify python learning_cli.py --version prints expected version and exits with code 0."""
    result = subprocess.run(
        [sys.executable, "learning_cli.py", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert result.returncode == 0, f"learning_cli.py --version failed:\n{result.stderr}"
    assert result.stdout.strip() == EXPECTED_VERSION


def test_agent_web_app_version_flag():
    """Verify python agent_web_app.py --version prints expected version and exits with code 0."""
    result = subprocess.run(
        [sys.executable, "agent_web_app.py", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert result.returncode == 0, f"agent_web_app.py --version failed:\n{result.stderr}"
    assert EXPECTED_VERSION in result.stdout

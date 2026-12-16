"""Scripts in scripts/ locate the project themselves, whatever the working directory."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_wave_parity_script_runs_outside_the_project_root(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "kiem_tra_wave.py")],
        cwd=tmp_path,
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "16" in result.stdout


def test_exchange_pair_script_imports_project_modules_from_any_folder(tmp_path):
    source = (ROOT / "scripts" / "check_exchange_pairs.py").read_text(encoding="utf-8")
    assert "Path(__file__).resolve().parents[1]" in source


def test_sqlite_table_document_matches_the_code():
    # Fails when a table is added or changed without regenerating the document,
    # or when two modules define the same table with different columns.
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "schema_map.py"), "--check"],
        cwd=ROOT,
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr

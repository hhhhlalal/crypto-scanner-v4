"""Regression checks for public entry points and recorded source identities."""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from learning.sources import code

ROOT = Path(__file__).resolve().parents[1]


def test_public_imports_work_from_a_cold_interpreter():
    # Import enrichment before PaperPortfolio. A warm module cache can hide
    # the circular import between the reporting and enrichment helpers.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import learning.portfolio.enrichment
from learning import LearningStore
from learning.store import LearningStore as Store
from learning.paper_portfolio import PaperPortfolio
from learning.paper_trade_tracker import PaperTradeTracker
from data_collector import DataCollector
from notifier import NtfyNotifier
from scanner.core import ScannerCore
from market_correlation import compute_correlation
from market import correlation
from predictor_model import ScoreResult
from scoring import ScoreResult as CurrentScore
assert LearningStore is Store
assert compute_correlation is correlation.compute_correlation
assert ScoreResult is CurrentScore
""",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "files",
    [
        code.COHORT_FILES,
        code.FORWARD_FILES,
        code.SCALP_FILES,
        code.PRODUCER_FILES,
        code.SESSION_FILES,
        code.EFFICACY_FILES,
    ],
)
def test_engine_sources_are_complete_and_independent_of_working_directory(files, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert files and len(set(files)) == len(files)
    digest = hashlib.sha256()
    for name in files:
        source = ROOT / name
        assert source.resolve().is_relative_to(ROOT)
        digest.update(source.read_bytes())
    digest.update(b"trial")
    assert code.code_hash(files, suffix=b"trial") == digest.hexdigest()


def test_incomplete_source_tree_cannot_be_fingerprinted(tmp_path, monkeypatch):
    monkeypatch.setattr(code, "ROOT", tmp_path)
    with pytest.raises(FileNotFoundError):
        code.file_hashes(("missing.py",))


def test_private_helpers_live_inside_their_packages():
    for folder, prefixes in (
        (ROOT, ("_collector_", "_notifier_")),
        (ROOT / "learning", ("_portfolio_", "_store_", "_tracker_")),
    ):
        assert not [p.name for p in folder.glob("*.py") if p.name.startswith(prefixes)]


# tp1_odds moved to learning/evaluation without an alias: only the CLI may read it.
MOVED_LEARNING_MODULES = {
    "contract_settlement": "portfolio", "cost_attribution": "evaluation",
    "data_quality": "storage", "execution_tape": "execution", "historical": "sources",
    "overview": "cli", "paper_backtest_reconcile": "research",
    "paper_vps_audit": "evaluation", "replay_inputs": "capture",
    "stop_cost_audit": "evaluation",
    "trade_lifecycle": "tracking", "us_sessions": "labs",
}


@pytest.mark.parametrize(("name", "package"), sorted(MOVED_LEARNING_MODULES.items()))
def test_old_learning_paths_are_the_moved_module(name, package):
    # The old name must be the same module object, so patch("learning.<old>.x")
    # still reaches the code that runs.
    result = subprocess.run(
        [sys.executable, "-c", f"""
import importlib
old = importlib.import_module("learning.{name}")
new = importlib.import_module("learning.{package}.{name}")
assert old is new, (old, new)
"""],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert result.returncode == 0, result.stderr
    assert (ROOT / "learning" / package / f"{name}.py").is_file()


def test_old_module_path_still_runs_as_a_command():
    result = subprocess.run(
        [sys.executable, "-m", "learning.replay_inputs", "--help"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout


def test_hashed_engine_files_stay_where_sessions_recorded_them():
    for files in (code.COHORT_FILES, code.FORWARD_FILES, code.SCALP_FILES,
                  code.PRODUCER_FILES, code.SESSION_FILES, code.EFFICACY_FILES):
        for name in files:
            source = (ROOT / name).read_text(encoding="utf-8")
            assert "sys.modules[__name__]" not in source, name

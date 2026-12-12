"""Go/no-go research verdict and the one-command research cycle."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from learning.feature_schema import MODEL_FEATURE_ORDER
from learning.research_report import (
    GoNoGoCriteria,
    build_research_report,
    evaluate_go_no_go,
    render_markdown,
)
from learning.store import LearningStore
from tests._gate_fixtures import gate_metrics

ROOT = Path(__file__).resolve().parents[1]


def _metrics(*, trades=200, expectancy=0.12, low=0.03, pooled=4.0, consistency=1.0,
             wf_trades=400, auc=0.56, drawdown=-8.0, portfolio_return=6.0):
    # trades / wf_trades are funded positions (portfolio-gate-v1), not signals.
    return gate_metrics(positions=trades, expectancy=expectancy, low=low, compounded=pooled,
                        share=consistency, wf_positions=wf_trades, auc=auc, drawdown=drawdown,
                        portfolio_return=portfolio_return)


def test_all_gates_pass_gives_go():
    report = evaluate_go_no_go(_metrics())
    assert report["verdict"] == "GO" and report["failed"] == []


@pytest.mark.parametrize("change, failed", [
    ({"expectancy": -0.01}, "holdout_signal_expectancy_pct"),
    ({"expectancy": 0.0}, "holdout_signal_expectancy_pct"),
    ({"low": -0.02}, "holdout_daily_bootstrap_low_pct"),
    ({"pooled": -0.01}, "walk_forward_compounded_return_pct"),
    ({"consistency": 1 / 3}, "walk_forward_profitable_share_registered"),
    ({"auc": 0.51}, "holdout_auc"),
    ({"drawdown": -35.0}, "holdout_portfolio_max_drawdown_pct"),
    ({"portfolio_return": -0.5}, "holdout_portfolio_return_pct"),
])
def test_any_failed_edge_gate_gives_no_go(change, failed):
    report = evaluate_go_no_go(_metrics(**change))
    assert report["verdict"] == "NO_GO"
    assert report["failed"] == [failed]


def test_two_of_three_profitable_folds_is_enough():
    assert evaluate_go_no_go(_metrics(consistency=2 / 3))["verdict"] == "GO"


def test_too_few_trades_is_insufficient_not_go():
    report = evaluate_go_no_go(_metrics(trades=30))
    assert report["verdict"] == "INSUFFICIENT_DATA"
    assert evaluate_go_no_go({})["verdict"] == "INSUFFICIENT_DATA"
    assert evaluate_go_no_go(_metrics(trades=30), GoNoGoCriteria(min_holdout_positions=20))["verdict"] == "GO"


def test_missing_or_nan_values_fail_the_gate():
    report = evaluate_go_no_go(_metrics(low=float("nan")))
    assert report["verdict"] == "NO_GO" and "holdout_daily_bootstrap_low_pct" in report["failed"]


def test_report_reads_latest_direction_run_and_renders(tmp_path):
    store = LearningStore(str(tmp_path / "r.db"))
    common = dict(strategy_version="sv", sample_count=500, feature_order=MODEL_FEATURE_ORDER,
                  model_path="m.txt", promoted=False, decision_reason="candidate_only")
    store.save_model_run(metrics=_metrics(expectancy=-0.2), run_id="old", **common)
    store.save_model_run(metrics=_metrics(), run_id="new", **common)
    store.save_model_run(metrics=_metrics(expectancy=-1), run_id="econ",
                         **{**common, "strategy_version": "economic:sv"})
    with store._connect() as conn:
        conn.execute("UPDATE model_runs SET created_at_ms=1 WHERE run_id='old'")
        conn.execute("UPDATE model_runs SET created_at_ms=3 WHERE run_id='econ'")
        conn.execute("UPDATE model_runs SET created_at_ms=2 WHERE run_id='new'")
    report = build_research_report(store, "sv")
    assert report["run"]["run_id"] == "new" and report["verdict"] == "GO"
    markdown = render_markdown(report)
    assert markdown.startswith("# Research verdict: GO")
    assert "| economic | holdout_signal_expectancy_pct | 0.12 |" in markdown
    json.dumps(report)
    assert build_research_report(LearningStore(str(tmp_path / "empty.db")))["verdict"] == "INSUFFICIENT_DATA"


def _env(tmp_path):
    return {**os.environ, "LEARNING_DB_PATH": str(tmp_path / "l.db"),
            "LEARNING_CANDIDATE_DIR": str(tmp_path / "cand"), "PYTHONIOENCODING": "utf-8"}


def test_cli_writes_reports_and_strict_mode_exits_2(tmp_path):
    command = [sys.executable, "learning_cli.py", "research-report",
               "--json", str(tmp_path / "out" / "v.json"), "--markdown", str(tmp_path / "out" / "v.md")]
    relaxed = subprocess.run(command, cwd=ROOT, env=_env(tmp_path), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
    assert relaxed.returncode == 0, relaxed.stderr
    assert json.loads((tmp_path / "out" / "v.json").read_text(encoding="utf-8"))["verdict"] == "INSUFFICIENT_DATA"
    strict = subprocess.run(command + ["--fail-on-no-go"], cwd=ROOT, env=_env(tmp_path),
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert strict.returncode == 2


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="bash script")
def test_research_cycle_script_runs_end_to_end_offline(tmp_path):
    env = {**_env(tmp_path), "SKIP_COLLECT": "1", "PYTHON_BIN": sys.executable,
           "REPORT_DIR": str(tmp_path / "rep")}
    result = subprocess.run(["bash", "deploy/training/research_cycle.sh"], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert result.returncode == 0, result.stdout + result.stderr
    latest = (tmp_path / "rep" / "LATEST.md").read_text(encoding="utf-8")
    assert latest.startswith("# Research verdict: INSUFFICIENT_DATA")
    runs = list((tmp_path / "rep").glob("*/train.json"))
    assert len(runs) == 1
    env["STRICT"] = "1"
    strict = subprocess.run(["bash", "deploy/training/research_cycle.sh"], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert strict.returncode == 2

import json

import pytest

from learning.tracking.stability import analyze, summarize
from portfolio_research import main
from tests.test_economic_evidence import fixture_registration, fixture_report, seal
from tests.test_p9_portfolio_replay import quote, replay, setup


def test_daily_expenses_include_standing_aside_and_rolling_windows():
    result = summarize([3., 0., 0., 3.] + [1.] * 27, 1.)
    assert result["net_after_operations_usdt"] == 2
    assert result["longest_underwater_days"] == 2
    assert result["rolling_30d_windows"] == 2
    assert result["worst_30d_usdt"] == 0
    assert result["positive_30d_share"] == .5
    assert summarize([0.], 0.)["worst_30d_usdt"] is None


def test_positive_evidence_still_needs_operating_cost_headroom():
    report = seal(dict(fixture_report(), sealed_cohort=True))
    locked = fixture_registration(report)
    small = analyze(report, 1., locked)
    assert small["status"] == "diagnostic_only"
    assert small["candidate_lower_usdt_per_day_after_operations"] == pytest.approx(11.)
    assert not small["auto_promote"] and not small["paper_ready"]
    blocked = analyze(report, 12., locked)
    assert "nonpositive_or_missing_daily_lower_bound_after_operations" in blocked["blocking_reasons"]
    assert "stress_after_operations_not_positive" in blocked["blocking_reasons"]


def test_missing_date_is_not_a_flat_day_and_tampering_is_detected():
    report = fixture_report()
    report["branches"]["candidate"]["equity_curve"].pop(3)
    with pytest.raises(ValueError):
        analyze(report, 0)
    result = analyze(seal(report), 0)
    assert "unobserved_calendar_days" in result["blocking_reasons"] and not result["branches"]
    with pytest.raises(ValueError):
        analyze(report, -1)


def test_cli_cannot_certify_a_fixture_or_overwrite_existing_output(tmp_path):
    replay(tmp_path, [setup(), quote(100., 1), quote(102., 2)])
    out = tmp_path / "cost.json"
    args = ["stability", "--report", str(tmp_path / "run" / "report.json"),
            "--daily-cost-usdt", "0.15", "--output", str(out)]
    assert main(args) == 1
    data = json.loads(out.read_text())
    assert data["status"] == "blocked" and "unobserved_source" in data["blocking_reasons"]
    with pytest.raises(SystemExit):
        main(args)

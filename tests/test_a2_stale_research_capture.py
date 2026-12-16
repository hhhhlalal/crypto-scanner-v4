"""forward-capture-keeps-stale-v1: stale scalp plans stay in the forward research cohort.

Before, ``capture_plan`` skipped plans whose trigger candle was 300 s or more
older than the decision. The plan was still a paper trade in the forward
window, so ``forward_report`` counted it as a missing capture and ended the run
as ``incomplete_capture``; the historical cohort never filtered on age.
"""

import json
from dataclasses import asdict
from types import SimpleNamespace as Obj
from unittest.mock import patch

from learning.research.scalp_research import (CAPTURE_POLICY, DAY, VERSION, ResearchConfig, ScalpResearch,
                                     encode, engine_fingerprint)
from tests.test_p05_partial_quantity import NOW, RULES, _tracker
from tests.test_p07b_decision_funnel import SYMBOL, _rows, _scalp

OTHER = "CCC/USDT:USDT"
STALE_AGE = 400_000


def _config():
    return ResearchConfig(max_plans=50, min_research=1, min_holdout=1, min_fills=1, min_days=1,
                          min_blocks=1, block_days=1, bootstrap_draws=10, forward_days=1)


def _lab(tracker, start):
    lab = ScalpResearch(tracker.store, config=_config())
    state = dict(version=VERSION, engine=engine_fingerprint(), config=asdict(_config()),
                 selected="breakout_retest", forward={"start_ms": start, "end_ms": start + DAY})
    with tracker.store._connect() as conn:
        conn.execute("INSERT INTO scalp_research_experiments VALUES (?,?,?,?,NULL,NULL)",
                     (lab.scope, 1, start, encode(state)))
    return lab


def _register(tracker, symbol, side, age):
    universe = {symbol: Obj(execution_rules=RULES, max_leverage=20, ohlcv={})}
    return tracker.register_scalp_setups(
        exchange="binance", scalp_signals=[_scalp(symbol, side)], universe=universe,
        ta_by_symbol={symbol: Obj(as_of_ms=NOW - age)}, now_ms=NOW)


def _captures(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute("SELECT trade_id, snapshot_json FROM scalp_research_captures")]


def test_stale_plan_is_captured_and_labelled(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    _lab(tracker, NOW - 500_000)
    assert _register(tracker, SYMBOL, "LONG", STALE_AGE)["registered"] == 1
    (capture,) = _captures(tracker)
    snap = json.loads(capture["snapshot_json"])
    # The snapshot stays anchored at the trigger candle, so it cannot see later bars.
    assert snap["signal_ms"] == NOW - STALE_AGE
    (row,) = _rows(tracker)
    assert row["outcome"] == "registered" and row["clock_status"] == "stale"
    assert row["reason"] == "clock_stale"  # no research_skip_signal_age_300s any more


def test_forward_report_counts_clocks_instead_of_missing(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    lab = _lab(tracker, NOW - 500_000)
    _register(tracker, SYMBOL, "LONG", STALE_AGE)
    _register(tracker, OTHER, "SHORT", 0)
    report = lab.forward_report(now_ms=NOW + 1)
    assert report["status"] == "collecting" and report["missing_capture"] == 0
    assert report["clock_status_counts"] == {"stale": 1, "fresh": 1}
    assert report["capture_policy"] == CAPTURE_POLICY


def test_stale_plan_no_longer_makes_the_forward_run_incomplete(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    lab = _lab(tracker, NOW - 500_000)
    _register(tracker, SYMBOL, "LONG", STALE_AGE)
    _register(tracker, OTHER, "SHORT", 0)
    outcome = {"utility": 1.0, "stress": 0.9, "filled": True}
    with patch("learning.research.scalp_research.observation", return_value=outcome):
        report = lab.forward_report(now_ms=NOW + 2 * DAY)
    assert report["status"] != "incomplete_capture" and report["missing_capture"] == 0
    assert report["comparison"]["setups"] == 2
    # Diagnostic without stale plans; it never sets the verdict.
    assert report["comparison_fresh_only"]["setups"] == 1


def test_plan_before_the_forward_window_is_still_not_captured(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    _lab(tracker, NOW - 100_000)  # the trigger candle predates the window
    _register(tracker, SYMBOL, "LONG", STALE_AGE)
    assert _captures(tracker) == []
    (row,) = _rows(tracker)
    assert row["reason"] == "clock_stale,research_skip_outside_forward_window"

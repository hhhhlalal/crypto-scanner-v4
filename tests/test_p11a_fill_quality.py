"""P1.1: mỗi lần khớp PAPER ghi nhãn dữ liệu nó dựa vào (fill-quality-v1)."""

from tests.contract_rules import for_contract, known_rule
import json
import pytest

from config.execution import ExecutionConfig
from learning.execution import fill_quality as fq
from learning.execution.costs import cost_breakdown
from learning.research.cohort import audit_database
import unittest

import tests.test_book_walk_entry as bw
from tests.test_p05_partial_quantity import _quote, _register, _trade, _tracker


# --- phân loại -------------------------------------------------------------

@pytest.mark.parametrize("quantity,touch,expected", [
    (1.0, 2.0, fq.WITHIN_TOUCH), (2.0, 2.0, fq.WITHIN_TOUCH), (2.5, 2.0, fq.BEYOND_TOUCH),
    (1.0, None, fq.QUANTITY_MISSING), (None, 2.0, fq.UNFUNDED), (0.0, 2.0, fq.UNFUNDED),
])
def test_touch_fill_is_within_or_beyond_the_visible_quantity(quantity, touch, expected):
    assert fq.classify_touch(quantity, touch) == expected


@pytest.mark.parametrize("plan,age,expected", [
    ({"status": "BOOK_WALK"}, 500, fq.BOOK_WALK_FRESH),
    ({"status": "BOOK_WALK"}, 2000, fq.BOOK_WALK_FRESH),
    ({"status": "BOOK_WALK"}, 2001, fq.BOOK_WALK_STALE),
    ({"status": "BOOK_WALK"}, None, fq.BOOK_WALK_STALE),
    ({"status": "BOOK_WALK"}, -5, fq.BOOK_WALK_STALE),
    ({"status": "TOUCH"}, None, fq.WITHIN_TOUCH),
    ({"status": "NO_DEPTH", "reason": "missing_depth_ladder"}, None, fq.BEYOND_TOUCH),
    ({"status": "NO_DEPTH", "reason": "missing_touch_quantity"}, None, fq.QUANTITY_MISSING),
])
def test_book_walk_entry_label(plan, age, expected):
    assert fq.classify_entry(plan, age, 2000) == expected


def test_approximate_labels_are_the_estimated_ones():
    assert fq.APPROXIMATE == {fq.BOOK_WALK_STALE, fq.BEYOND_TOUCH, fq.QUANTITY_MISSING,
                              fq.UNLABELED}
    assert fq.label(fq.BOOK_WALK_STALE)["approximate"] is True
    assert fq.label(fq.WITHIN_TOUCH)["approximate"] is False


def test_fresh_ladder_age_must_not_exceed_the_max_age():
    with pytest.raises(ValueError):
        ExecutionConfig(book_walk_fresh_ladder_age_ms=900_001)
    assert ExecutionConfig().book_walk_fresh_ladder_age_ms == 2000


# --- đường khớp trực tiếp ----------------------------------------------------

class LiveEntryLabels(unittest.TestCase):
    """Cùng fixture với test book walk; giá khớp không đổi, chỉ thêm nhãn."""

    stamp = bw.LiveMatchingBookWalkTests.stamp
    def setUp(self):
        bw.LiveMatchingBookWalkTests.setUp(self)
        # Có rule hợp đồng để cổng capital-eligibility-v1 cấp vốn.
        rules = known_rule(contract_size=1, quantity_step=1e-9, min_quantity=1e-9, price_tick=.01)
        with self.store._connect() as conn:
            for trade_id, symbol, exchange in conn.execute(
                    "SELECT paper_trade_id, symbol, exchange FROM paper_trades").fetchall():
                conn.execute("UPDATE paper_trades SET exchange_rules_json=? WHERE paper_trade_id=?",
                             (json.dumps(for_contract(rules, symbol, exchange)), trade_id))

    row = bw.LiveMatchingBookWalkTests.row
    set_ladder = bw.LiveMatchingBookWalkTests.set_ladder
    tick = bw.LiveMatchingBookWalkTests.tick
    THIN = {**bw.LADDER, "ask_levels": [[100.01, 1e-7], [100.05, 2e-6], [100.10, 1.0]]}

    def entry_label(self):
        return json.loads(self.row()["entry_fill_json"])

    def test_fresh_ladder_walk_is_labelled_fresh(self):
        self.set_ladder(self.THIN, observed_offset=0)
        self.tick(1e-7)
        label = self.entry_label()
        assert label["status"] == "BOOK_WALK"
        assert label["fill_quality"] == fq.BOOK_WALK_FRESH
        assert label["ladder_age_ms"] == 1 and label["approximate"] is False

    def test_old_ladder_still_walks_but_is_marked_approximate(self):
        self.set_ladder(self.THIN, observed_offset=-600_000)   # 10 phút, dưới trần 15 phút
        self.tick(1e-7)
        trade, label = self.row(), self.entry_label()
        assert trade["actual_entry_price"] > 100.01              # hành vi khớp giữ nguyên
        assert label["fill_quality"] == fq.BOOK_WALK_STALE
        assert label["ladder_age_ms"] == 600_001 and label["approximate"] is True

    def test_order_inside_top_of_book_is_within_touch(self):
        self.tick(1000.0)
        assert self.entry_label()["fill_quality"] == fq.WITHIN_TOUCH


def test_entry_without_book_walk_still_gets_a_label(tmp_path, monkeypatch):
    import config.execution as execution
    monkeypatch.setattr(execution, "EXECUTION",
                        ExecutionConfig(book_walk_enabled=False))
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, _ = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    trade, position = _trade(tracker)
    label = json.loads(trade["entry_fill_json"])
    assert position["allocation_status"] == "OPEN"
    assert label["fill_quality"] == fq.WITHIN_TOUCH
    assert label["entry_quantity_base"] == pytest.approx(position["quantity"])
    assert label["touch_quantity"] == 1000.0


def _exit_events(tracker):
    with tracker.store._connect() as conn:
        return {row["event_type"]: json.loads(row["metadata_json"]) for row in conn.execute(
            "SELECT event_type, metadata_json FROM paper_trade_events")}


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_stop_through_thin_book_is_marked_beyond_touch(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    quantity = _trade(tracker)[1]["quantity"]
    _quote(tracker, symbol, plan.stop_loss - .05 * d, 2, d, depth=quantity / 10)
    meta = _exit_events(tracker)["SL"]
    assert meta["fill_quality"] == fq.BEYOND_TOUCH and meta["approximate"] is True
    assert meta["exit_quantity_base"] == pytest.approx(quantity)
    assert meta["touch_quantity"] == pytest.approx(quantity / 10)


def test_partial_and_final_exit_label_their_own_quantity(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    quantity = _trade(tracker)[1]["quantity"]
    _quote(tracker, symbol, plan.take_profit, 2, d)
    fraction = _trade(tracker)[0]["partial_fraction_applied"]
    _quote(tracker, symbol, plan.take_profit_2, 3, d)
    events = _exit_events(tracker)
    assert events["PARTIAL_TP"]["exit_quantity_base"] == pytest.approx(quantity * fraction)
    assert events["TP1"]["exit_quantity_base"] == pytest.approx(quantity * (1 - fraction))
    assert events["PARTIAL_TP"]["fill_quality"] == events["TP1"]["fill_quality"] == fq.WITHIN_TOUCH


# --- tổng hợp và chặn xét duyệt ----------------------------------------------

def _closed_trade(tmp_path, exit_depth=1000.):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    quantity = _trade(tracker)[1]["quantity"]
    _quote(tracker, symbol, plan.stop_loss - .05, 2, d, depth=exit_depth * quantity)
    tracker.portfolio.sync()
    return tracker


def test_summary_counts_each_funded_fill(tmp_path):
    tracker = _closed_trade(tmp_path)
    with tracker.store._connect() as conn:
        report = fq.summary(conn)
    assert report["fills"] == 2 and report["approximate_fills"] == 0
    assert report["confidence"] == "full"
    assert {g["leg"] for g in report["groups"]} == {"entry", "exit"}


def test_approximate_exit_blocks_the_research_audit(tmp_path):
    tracker = _closed_trade(tmp_path, exit_depth=0.1)
    with tracker.store._connect() as conn:
        report = fq.summary(conn)
    assert report["approximate_share"] == pytest.approx(0.5)
    assert report["confidence"] == "blocked"
    audit = audit_database(tracker.store.database_path)
    assert "approximate_execution_data" in audit["blocking_reasons"]
    assert audit["fill_quality"]["approximate_fills"] == 1


def test_small_share_lowers_confidence_without_blocking(tmp_path):
    tracker = _closed_trade(tmp_path, exit_depth=0.1)
    with tracker.store._connect() as conn:
        assert fq.summary(conn, max_approximate_share=0.5)["confidence"] == "reduced"


def test_rows_written_before_the_version_count_as_unknown(tmp_path):
    tracker = _closed_trade(tmp_path)
    with tracker.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET entry_fill_json='{}'")
        report = fq.summary(conn)
    by_quality = {q for g in report["groups"] for q in g["by_quality"]}
    assert fq.UNLABELED in by_quality and report["approximate_fills"] == 1


# --- chi phí theo nhóm -------------------------------------------------------

def test_cost_breakdown_groups_closed_positions(tmp_path):
    tracker = _closed_trade(tmp_path)
    with tracker.store._connect() as conn:
        report = cost_breakdown(conn)
        position = dict(conn.execute("SELECT * FROM paper_portfolio_positions").fetchone())
    expected = position["cost_usdt"] / position["notional_usdt"] * 10_000
    symbol = report["by"]["symbol"]["AAA/USDT:USDT"]
    assert symbol["positions"] == 1 and symbol["mean_cost_bps"] == pytest.approx(expected)
    assert sum(b["positions"] for b in report["by"]["utc_hour"].values()) == 1
    assert set(report["by"]) == {"symbol", "utc_hour", "size", "volatility"}


"""Acceptance tests with synthetic candles, actual sizing and disposable PAPER ledgers."""

import json
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from learning.evaluation.paper_observations import scalp
from learning.paper_lab.books import LIMITS, ledger, tracker_for
from learning.paper_lab.replacement import classify, schedule
from learning.store import LearningStore
from learning.wave.replay import replay
from tests.test_paper_eligibility import NOW, quote, register, tracker_at
from tests.test_wave_replay import IV, T, sample


def make_gap(store, direction, step=0.01):
    _, case = sample(store, "LONG" if direction == 1 else "SHORT")
    rules = {
        "price_tick": 0.1,
        "quantity_step": step,
        "min_quantity": step,
        "min_notional": 5,
        "contract_size": 1,
        "source": "exchange_metadata",
        "received_ms": T,
        "event_ms": T,
        "effective_at_ms": T,
        "exchange": "binanceusdm",
        "symbol": case.row["symbol"],
    }
    fields = {
        "stop_loss": 100 - 2 * direction,
        "take_profit_1": 100 + 4 * direction,
        "policy_version": "rr-adaptive-exit-v1",
        "signal_decided_at_ms": T + 3000,
        "fill_eligible_at_ms": T + 3000,
        "max_leverage_at_signal": 10,
        "bid_depth_notional_at_signal": 500000,
        "ask_depth_notional_at_signal": 500000,
        "decision_bid_depth": 500000,
        "decision_ask_depth": 500000,
        "exchange_rules_json": json.dumps(rules),
        "entry_expiry_bars": 2,
    }
    case.row.update(fields)
    prices = [
        (0, 0.2, -0.1, 0.1),
        (-0.3, 0.2, -0.4, 0),
        (0.2, 2.3, -0.5, 2.15),
        (-3, -2.5, -3.5, -3.1),
    ]
    for bar, (o, h, l, c) in zip(case.bars, prices):
        low, high = sorted((100 + direction * l, 100 + direction * h))
        bar.update(
            open=100 + direction * o, high=high, low=low, close=100 + direction * c
        )
    with store._connect() as db:
        db.execute(
            "UPDATE paper_trades SET " + ",".join(k + "=?" for k in fields),
            tuple(fields.values()),
        )
        db.executemany(
            """UPDATE bars SET open=:open, high=:high, low=:low, close=:close, ingested_at_ms=:arrival
                      WHERE event_time_ms=:event_time_ms""",
            [dict(b, arrival=b["event_time_ms"] + IV + 2000) for b in case.bars],
        )
    return tracker_for(store), case


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("side", [1, -1])
def test_late_exit_after_entry_deadline_does_not_release_slot(tmp_path, replace, side):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, first = make_gap(store, side)
        later = deepcopy(first)
        at = T + 4 * IV
        later.row.update(paper_trade_id="later", signal_time_ms=at)

        def attempt(delay):
            later.row.update(
                signal_decided_at_ms=at + delay, fill_eligible_at_ms=at + delay
            )
            paths = {
                first.key: replay(tracker, first, "E0"),
                "later": {"plan_status": "NO_FILL_EXPIRED"},
            }
            chosen, _, actions = schedule(
                tracker, [first, later], paths, NS(blocked=[]), T, T + 40 * IV, replace
            )
            return [c.key for c in chosen], actions

        with store._connect() as db:
            db.execute(
                "UPDATE bars SET ingested_at_ms=? WHERE event_time_ms=?",
                (at + 10000, at - IV),
            )
        late = attempt(3000)
        assert late[0] == [first.key] and late[1]["counts"] == {"late_exit_bars": 1}
        assert attempt(10000)[0] == [first.key, "later"]
        lo, hi = sorted((100 + side * 0.2, 100 + side * 1.7))
        first.bars[3].update(open=100 + side, low=lo, high=hi, close=100 + side * 1.2)
        with store._connect() as db:
            db.execute(
                """UPDATE bars SET open=:open,low=:low,high=:high,close=:close
                         WHERE event_time_ms=:event_time_ms""",
                first.bars[3],
            )
        assert attempt(3000) == late
        assert attempt(10000)[0] == [first.key]
        with store._connect() as db:
            db.execute("DELETE FROM bars WHERE event_time_ms=?", (at - 2 * IV,))
        assert attempt(10000)[1]["counts"] == {"late_exit_bars": 1}


def test_late_confirmation_is_not_a_known_fill(tmp_path):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        _, c = make_gap(store, 1)
        row = dict(c.row, signal_time_ms=T + IV)
        blocker = {"paper_trade_id": c.key}
        for future in (
            {"fill_time_ms": T + 2 * IV},
            {"plan_status": "NO_FILL_EXPIRED"},
        ):
            assert classify(
                c,
                future,
                blocker,
                row,
                IV,
                T + 2 * IV + 3000,
                received_through=T + IV,
                allow_replace=True,
            ) == ("late_bars", 0)


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("variant", ["E0", "K3"])
@pytest.mark.parametrize("step,partial", [(0.15, False), (0.01, True)])
def test_funded_gap_reports_settlement_after_rounding(
    tmp_path, side, variant, step, partial
):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, c = make_gap(store, side, step)
        c.row["_research_horizon_ms"] = T + 15 * IV
        with store._connect() as db:
            db.execute(
                "INSERT INTO funding_rates VALUES (?,?,?,?,?,?)",
                ("binance", c.row["symbol"], T + 4 * IV, 0.001, 100, T + 4 * IV + 2000),
            )
        path = replay(tracker, c, variant, LIMITS)
        report = ledger(
            tracker,
            [c],
            {c.key: path},
            "A" if variant == "E0" else variant,
            [T // 86400000],
            0,
        )
        actual = report["settled_by_id"][c.key]
        assert report["projected_reasons"] == {"BREAKEVEN_AFTER_PARTIAL": 1}
        assert report["reasons"] == {
            ("BREAKEVEN_AFTER_PARTIAL" if partial else "BREAKEVEN"): 1
        }
        assert report["gap_exits"] == 1 and actual["gap"]
        assert actual["exit_price"] == 100 - 3 * side and actual["active_stop"] == 100
        assert actual["be_effective_ms"] == T + 3 * IV
        assert actual["applied_fraction"] == (0.5 if partial else 0)
        assert actual["partial_contracts"] == pytest.approx(
            actual["filled_contracts"] * actual["applied_fraction"]
        )
        assert actual["gross_r"] == pytest.approx(-0.35 if partial else -1.5)
        assert actual["gap_loss_r"] == pytest.approx(0.75 if partial else 1.5)
        assert actual["funding_verified"] and actual["funding_usdt"] == pytest.approx(
            -side * 0.1 * (actual["filled_contracts"] - actual["partial_contracts"])
        )
        assert actual["gross_usdt"] - actual["cost_usdt"] == pytest.approx(
            report["net_usdt"]
        )
        assert report["cash_reconciled"] and report["reconciled"]
        with store._connect() as db:
            assert not db.execute(
                "SELECT COUNT(*) FROM paper_portfolio_positions"
            ).fetchone()[0]
            db.execute("UPDATE funding_rates SET ingested_at_ms=?", (T + 16 * IV,))
        assert replay(tracker, c, variant)["realized_funding_rate_sum_long"] is None


@pytest.mark.parametrize("side", [1, -1])
def test_scalp_attribution_requires_executable_quote(tmp_path, side):
    tracker = tracker_at(tmp_path)
    with closing(tracker.store):
        assert register(tracker, side)["registered"] == 1
        assert quote(tracker, 1, quantity=500)["filled"] == 1
        with tracker.store._connect() as db:
            for status, group in (
                ("OPEN", "funded"),
                ("RESEARCH_ONLY_MISSING_INPUTS", "missing_inputs"),
                ("REJECTED_EXCHANGE_RULES", "exchange_rules"),
                ("REJECTED_NO_FREE_MARGIN", "capital_or_risk"),
            ):
                db.execute(
                    "UPDATE paper_portfolio_positions SET allocation_status=?",
                    (status,),
                )
                result = scalp(db, NOW, NOW + 1)["capital"]
                assert list(result["quote_allocations"].values()) == [{group: 1}]
            db.execute("DELETE FROM paper_trade_events WHERE event_type='ENTRY_FILLED'")
            result = scalp(db, NOW, NOW + 1)["capital"]
            assert (
                not result["quote_allocations"]
                and result["evidence"]["unverified_fill"] == 1
            )


@pytest.mark.parametrize("replace", [True, False])
def test_missing_final_label_cannot_remove_a_pending_reservation(tmp_path, replace):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, first = make_gap(store, 1)
        later = deepcopy(first)
        later.row.update(
            paper_trade_id="later",
            signal_time_ms=T + IV,
            signal_decided_at_ms=T + IV + 3000,
        )
        journal = NS(
            blocked=[],
            registered={first.key: (T + 3000, "COIN")},
            scope="binance:wave-test:rr-adaptive-exit-v1:15m",
        )
        with store._connect() as db:
            db.execute(
                "UPDATE paper_trades SET status='WAIT_ENTRY',fill_time_ms=NULL, exit_time_ms=NULL"
            )
        paths = {"later": {"plan_status": "NO_FILL_EXPIRED"}}
        chosen, outcomes, actions = schedule(
            tracker, [later], paths, journal, T, T + 30 * IV, replace
        )
        assert [c.key for c in chosen] == [first.key]
        assert outcomes[first.key]["plan_status"] == "UNKNOWN"
        assert actions["counts"] == {"slot_reserved": 1}


def test_concurrent_orders_compete_without_double_counting_projected_gaps(tmp_path):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, first = make_gap(store, 1)
        other = deepcopy(first)
        other.row["paper_trade_id"] = "second"
        cases = [first, other]
        paths = {c.key: replay(tracker, c, "E0") for c in cases}
        report = ledger(tracker, cases, paths, "A", [T // 86400000], 0)
        assert report == ledger(tracker, cases[::-1], paths, "A", [T // 86400000], 0)
        assert report["projected_gap_exits"] == report["fills"] == 2
        assert report["gap_exits"] == report["funded"] == 1
        assert report["counts"]["symbol_already_open"] == 1
        assert report["cash_reconciled"] and report["max_entry_risk_pct"] <= 1.0


def test_scalp_preflight_is_counted_before_quote_or_allocation(tmp_path):
    tracker = tracker_at(tmp_path)
    with closing(tracker.store):
        assert register(tracker, 1, min_notional=500)["rejected_exchange_rules"] == 1
        with tracker.store._connect() as db:
            result = scalp(db, NOW, NOW + 1)["capital"]
        assert result["preflight_exchange_rules"] == {"below_min_notional": 1}
        assert (
            not result["quote_allocations"]
            and result["evidence"]["executable_quote"] == 0
        )


@pytest.mark.parametrize("side", [1, -1])
def test_next_open_gap_is_a_single_resolved_exit(tmp_path, side):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, c = make_gap(store, side)
        path = replay(tracker, c, "next_open")
        assert path["execution_status"] == "SL_GAP_AFTER_PARTIAL"
        assert path["gap_exit"] and path["exit_price"] == 100 - 3 * side
        assert path["gross_r"] == pytest.approx(0.4 - 0.5 * 3.2 / 2.2)


def test_two_symbols_share_one_risk_budget(tmp_path, monkeypatch):
    from dataclasses import replace

    from learning.wave import book
    from tests.contract_rules import for_contract
    from tests.test_p05_partial_quantity import RULES

    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker = tracker_for(store)
        cases = []
        for i, side in enumerate(("LONG", "SHORT")):
            _, c = sample(store, side, symbol=f"C{i}/USDT", wins=False)
            c.row.update(
                decision_bid_depth=1e6,
                decision_ask_depth=1e6,
                max_leverage_at_signal=20,
                exchange_rules_json=json.dumps(for_contract(RULES, c.row["symbol"])),
            )
            cases.append(c)
        paths = {c.key: replay(tracker, c, "E0") for c in cases}

        def run(items):
            return ledger(
                tracker,
                items,
                {c.key: paths[c.key] for c in items},
                "A",
                [T // 86400000],
                0,
            )

        monkeypatch.setattr(
            book,
            "PAPER_PORTFOLIO",
            replace(
                book.PAPER_PORTFOLIO,
                max_total_open_risk_pct=0.4,
                max_same_side_open_risk_pct=0.4,
            ),
        )
        assert all(run([c])["funded"] == 1 for c in cases)
        combined = run(cases)
        assert combined == run(cases[::-1])
        assert (
            combined["funded"] == 1
            and combined["counts"]["quantity_rounds_to_zero"] == 1
        )
        assert combined["cumulative_risk_usdt"] <= 0.4 and combined["cash_reconciled"]

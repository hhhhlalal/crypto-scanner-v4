"""Synthetic acceptance for the offline PAPER lab, no exchange or user ledger."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab import trial
from learning.paper_lab.__main__ import arguments, run
from learning.paper_lab.books import cost_filter, run_books
from learning.paper_lab.experiments import benchmark, candidate, ml
from learning.paper_lab.journal import DAY, Observations
from learning.paper_lab.replacement import classify, deadline
from learning.store import LearningStore
from learning.wave.replay import replay
from learning.wave.snapshot import snapshot
from tests.test_vps_snapshot import GRACE, IV, NOW, _tracker, bars, scan
from tests.test_wave_lab import database as wave_database
from tests.test_wave_replay import sample

END = NOW + 100 * IV
POLICY = "confirmed-partial-v1"
STRATEGY = "swing-v1"


@pytest.fixture(autouse=True)
def private_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_REVIEW_REGISTRY", str(tmp_path / "registry.db"))


def database(tmp_path):
    # The simulated market is in 2030. Ingestion must use the simulated clock
    # as well, rather than the wall time of the CI host.
    path = wave_database(tmp_path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE bars SET ingested_at_ms=event_time_ms+?", (IV + GRACE,))
    return path


def journal(tmp_path, path, asset="COIN"):
    with snapshot(path) as store, store._connect() as db:
        key, t = db.execute(
            "SELECT paper_trade_id,signal_decided_at_ms FROM paper_trades"
        ).fetchone()
    dest = tmp_path / "observed.db"
    scope = f"binance:{STRATEGY}:{POLICY}:15m"
    observer.write(
        dest,
        "wave",
        "x",
        t,
        {
            "scope": scope,
            "losses": {},
            "rows": [
                {
                    "intent_id": key,
                    "decision_ms": t,
                    "asset": asset,
                    "invalid": "missing_bar_or_atr",
                    "outcome": "registered",
                    "symbol": "TEST",
                    "close_ms": None,
                }
            ],
        },
    )
    return Observations(dest, STRATEGY, POLICY, "binance", NOW, END, features=True)


@pytest.mark.parametrize(
    "asset,kept", [("EQUITY", False), ("COIN", True), (None, True)]
)
def test_books_share_one_feed_and_do_not_write_source(tmp_path, asset, kept):
    path = database(tmp_path)
    before = sha256(path.read_bytes()).digest()
    obs = journal(tmp_path, path, asset)
    with snapshot(path, fingerprint=True) as store:
        out = run_books(store, obs, STRATEGY, POLICY, NOW, END, 0.1)
        assert out["scope"]["verified"] == 1
        assert out["scope"]["mismatched_decisions"] == 0
        assert (
            out["parity"]["identical_A"]
            and out["parity"]["cash"]["status"] == "matched"
        )
        assert not out["parity"]["discrepancies"]
        books = out["books"]
        assert set(books) == {"A", "T1", "K2", "K3", "K9_0", "K9"}
        assert books["A"]["funded"] == 1 and books["T1"]["funded"] == int(kept)
        assert books["A"]["max_entry_risk_pct"] <= 1
        assert all(b["reconciled"] and b["cash_reconciled"] for b in books.values())
        assert books["A"]["daily"] == books["K9_0"]["daily"] == books["K9"]["daily"]
        assert "cash_usdt" not in json.dumps(trial.quality(out))
        stress = run_books(store, obs, STRATEGY, POLICY, NOW, END, 0.1, stress=True)
        assert stress["stress"] and not stress["auto_promote"]
        output = ml(store, obs, NOW, END, STRATEGY, POLICY)
        assert output["direction"]["status"] == "insufficient_data"
        assert output["execution"]["eligible_rows"] == 1
        json.dumps([output, out, stress], allow_nan=False)
    assert sha256(path.read_bytes()).digest() == before


def test_cost_uses_legal_confirmation_tick_and_ex_ante_cost_only():
    case = SimpleNamespace(row={"exchange_rules_json": '{"price_tick":0.01}'})
    p = {
        "paper_trade_id": "test",
        "plan_status": "SL",
        "fill_time_ms": 100,
        "actual_entry_price": 12.03,
        "fill": {"cost_r": 0.2},
        "net_r": -1.5,
        "cost_r": 1.4,
    }
    assert cost_filter(case, p) is p
    assert cost_filter(case, dict(p, actual_entry_price=12.031))["reason"] == "off_tick"
    assert (
        cost_filter(case, dict(p, fill={"cost_r": 0.201}, net_r=10))["plan_status"]
        == "SKIP"
    )
    case.row["exchange_rules_json"] = "{}"
    assert cost_filter(case, p)["plan_status"] == "UNKNOWN"


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_k3_requires_partial_and_one_r_and_falls_back_when_indivisible(
    tmp_path, side, d
):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        tracker, c = sample(store, side)
        c.row.update(break_even_trigger_r=0.6, partial_tp_r=0.8)
        for i, (op, hi, lo, close) in enumerate(
            [(0, 0.9, -0.2, 0.8), (0.7, 1.15, -0.25, 1.1), (0.9, 1, -0.3, 0.3)], 1
        ):
            low, high = sorted((100 + d * lo, 100 + d * hi))
            c.bars[i].update(
                open=100 + d * op, low=low, high=high, close=100 + d * close
            )
        a = replay(tracker, c, "E0")
        k = replay(tracker, c, "K3")
        assert (
            k["partial_time_ms"] and k["outcome_time_ms"] == a["outcome_time_ms"] + IV
        )
        assert k["plan_status"] == "BREAKEVEN_AFTER_PARTIAL"
        assert replay(tracker, c, "K3", fraction_override=0) == replay(
            tracker, c, "E0", fraction_override=0
        )
        c.row["partial_tp_r"] = 1.2
        assert not replay(tracker, c, "K3")["break_even_armed"]


def test_blocker_capture_and_isolated_replacement(tmp_path, monkeypatch):
    path = tmp_path / "wave.db"
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    tracker = _tracker(tmp_path, 0.5)
    with closing(tracker.store):
        scan(tracker, NOW + GRACE, NOW + 5000)
        for i in (1, 2):
            t = NOW + i * IV
            assert scan(tracker, t + GRACE, t + 5000, t, t)["blocked_active"] == 1
        bars(tracker, 60)
        with tracker.store._connect() as db:
            db.execute("UPDATE bars SET ingested_at_ms=event_time_ms+?", (IV + GRACE,))
    observer.flush()
    original = list(observer.read(path, "wave"))
    assert len(original) == 3
    for row in original[1:]:
        data = row["rows"][0]
        assert (
            data["replacement"]["blockers"][0]["paper_trade_id"]
            == original[0]["rows"][0]["intent_id"]
        )
        assert data["replacement"]["row"]["signal_decided_at_ms"] == data["decision_ms"]
        # This unit fixture has no full multi-timeframe clock. Restore one for planner testing.
        data["invalid"] = None
    test = tmp_path / "planner.db"
    for i, entry in enumerate(original):
        observer.write(test, "wave", str(i), entry["rows"][0]["decision_ms"], entry)
    obs = Observations(test, STRATEGY, POLICY, "binance", NOW, END)
    with snapshot(tmp_path / "paper.db") as store:
        out = run_books(store, obs, STRATEGY, POLICY, NOW, END)
        assert out["books"]["K9"]["changes"]["counts"]["replaced"] == 1
        assert out["books"]["K9"]["setups"] == 1
        assert out["books"]["K9_0"]["changes"]["trace"] == []
        with store._connect() as db:
            assert db.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0] == 1


def test_expiry_last_bar_and_late_receipt(tmp_path):
    with closing(LearningStore(str(tmp_path / "paper.db"))) as store:
        _, old = sample(store)
        old.row["entry_expiry_bars"] = 8
        start = old.row["signal_time_ms"]
        old.row["signal_decided_at_ms"] = start + GRACE
        limit = deadline(old)
        blocker = {
            "paper_trade_id": old.key,
            "entry_touch_time_ms": None,
            "fill_time_ms": None,
        }
        p = {"plan_status": "NO_FILL_EXPIRED"}
        row = dict(old.row, signal_time_ms=start + IV)

        def check(time, got, path=p):
            return classify(
                old,
                path,
                blocker,
                row,
                IV,
                time,
                received_through=got,
                allow_replace=True,
            )

        assert check(start + IV + 5000, start + IV) == ("replaced", 7)
        assert (
            check(start + IV + 5000, start + IV, dict(p, entry_touch_time_ms=start))[0]
            == "already_touched"
        )
        assert check(limit + GRACE, limit - IV)[0] == "late_bars"
        assert (
            check(limit + GRACE, limit, dict(p, fill_time_ms=limit))[0]
            == "already_filled"
        )
        row["signal_time_ms"] = limit
        assert check(limit + GRACE, limit)[0] == "released"
        assert check(limit - GRACE, limit - IV)[0] == "no_complete_bar"


def test_direction_holdout_labels_purged_before_scaling():
    rows = [
        (n * DAY // 20, (n + 12) * DAY // 20, [n % 5, n % 2, 1], n % 2)
        for n in range(850)
    ]
    result = candidate(rows)
    assert result["purged"] == 12 and result["status"] == "offline_candidate"
    changed = deepcopy(rows)
    changed[-1][2][0] = 100000
    assert candidate(changed)["coef"] == result["coef"]
    assert candidate(rows[:400])["status"] == "insufficient_data"


def test_stop_rules_and_integer_null():
    weights = trial.bootstrap_weights(30)
    x = np.zeros(30, dtype=int)
    assert trial.lower_bound(x, weights) == 0
    assert trial.lower_bound(x + 1, weights) == pytest.approx(1)
    assert set(trial.calibration(weights)["rejection_rates"]) == {
        "integer",
        "dependent",
        "left_skew",
    }
    rows = [
        {"day": i, "settlements": 10, "equity_usdt": 90 if i in (3, 5) else 100}
        for i in range(30)
    ]
    book = {
        "status": "shadow",
        "reconciled": True,
        "cash_reconciled": True,
        "daily": rows,
        "funded": 300,
    }
    assert "risk" in trial.assess(book, list(range(30)))[0]
    book["funded"] = 199
    assert "insufficient_sample" in trial.assess(book, list(range(30)))[0]


def test_prospective_lock_and_single_review(tmp_path, monkeypatch):
    source = {
        "commit": "a" * 40,
        "settings": "test",
        "strategy": STRATEGY,
        "policy": POLICY,
    }
    monkeypatch.setattr(trial, "configuration", lambda: source)
    start = NOW // DAY * DAY
    end = start + 30 * DAY
    args = {
        "start": start,
        "end": end,
        "lift": 0.01,
        "opex": 0.1,
        "exchange": "binance",
        "now": start - 1000,
    }
    lock = tmp_path / "plan.json"
    with pytest.raises(ValueError):
        trial.register(lock, **dict(args, now=start))
    token = trial.register(lock, **args)["sha256"]
    with pytest.raises(FileExistsError):
        trial.register(lock, **args)
    with pytest.raises(ValueError):
        trial.load(lock, "different")
    db = database(tmp_path)
    journal(tmp_path, db)

    def execute(name, t):
        argv = [
            name,
            "--db",
            str(db),
            "--journal",
            str(tmp_path / "observed.db"),
            "--lock",
            str(lock),
            "--digest",
            token,
        ]
        return run(arguments().parse_args(argv), t)

    with pytest.raises(ValueError):
        execute("evaluate", end - 1)
    assert execute("quality", end - 1)["mode"] == "quality_only"
    result = execute("evaluate", end)
    assert all(b["status"] == "hold_A" for b in result["verdicts"].values())
    with pytest.raises(ValueError):
        execute("evaluate", end + 1)


def test_archive_dedup_and_conflicting_scan(tmp_path):
    db = database(tmp_path)
    original = journal(tmp_path, db)
    first = tmp_path / "observed.db"
    second = tmp_path / "extra.db"
    obs = Observations([first, first], STRATEGY, POLICY, "binance", NOW, END)
    assert obs.fingerprint == original.fingerprint and obs.count == 1
    raw = next(observer.read(first, "wave"))
    raw["losses"] = {"write": 1}
    observer.write(second, "wave", "x", raw["rows"][0]["decision_ms"], raw)
    with pytest.raises(ValueError, match="Conflicting"):
        Observations([first, second], STRATEGY, POLICY, "binance", NOW, END)


def test_cache_benchmark_reuses_only_closed_frames(tmp_path):
    with (
        closing(LearningStore(str(tmp_path / "paper.db"))) as store,
        store._connect() as db,
    ):
        for i in range(300):
            price = 100.0 + i * 0.02
            db.execute(
                "INSERT INTO bars VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "binance",
                    "X",
                    "15m",
                    NOW + i * IV,
                    price,
                    price + 1,
                    price - 1,
                    price,
                    10.0,
                    NOW + (i + 1) * IV + 1000,
                ),
            )
        report = benchmark(db, NOW, NOW + 301 * IV, cycles=3)
        assert report["cache_hits"] == 3 and report["calls"] == 6
        assert (
            not report["mismatches"]
            and not report["rank_changes"]
            and not report["target_met"]
        )


def test_frozen_A_registration_rejects_policy_and_risk_drift(monkeypatch, tmp_path):
    from dataclasses import replace

    monkeypatch.setenv("SCANNER_COMMIT_SHA", "a" * 40)
    policy = replace(
        trial.TRADE_LIFECYCLE,
        policy_version="rr-adaptive-exit-v1",
        partial_tp_r=0.8,
        partial_tp_fraction=0.5,
        min_net_risk_reward=1.2,
        require_retest_confirmation=True,
        wave_min_zone_atr=0.1,
        partial_remainder_costs=True,
    )
    monkeypatch.setattr(trial, "TRADE_LIFECYCLE", policy)
    monkeypatch.setattr(
        trial,
        "POLICY_GOVERNANCE",
        replace(trial.POLICY_GOVERNANCE, auto_run_daily=False),
    )
    monkeypatch.setattr(trial, "LEARNING", replace(trial.LEARNING, auto_promote=False))
    args = {
        "start": 100 * DAY,
        "end": 130 * DAY,
        "lift": 0.01,
        "opex": 0.1,
        "exchange": "binance",
        "now": 99 * DAY,
    }
    file = tmp_path / "lock.json"
    lock = trial.register(file, **args)
    assert trial.load(file, lock["sha256"]) == lock["terms"]
    monkeypatch.setattr(
        trial, "TRADE_LIFECYCLE", replace(policy, partial_tp_fraction=0.8)
    )
    with pytest.raises(ValueError, match="settings"):
        trial.load(file, lock["sha256"])
    monkeypatch.setattr(trial, "TRADE_LIFECYCLE", policy)
    monkeypatch.setattr(
        trial,
        "PAPER_PORTFOLIO",
        replace(trial.PAPER_PORTFOLIO, max_margin_per_trade_pct=5.0),
    )
    invalid = tmp_path / "new.json"
    with pytest.raises(ValueError, match="settings"):
        trial.register(invalid, **args)
    assert not invalid.exists()

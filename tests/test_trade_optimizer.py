import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace as NS

import pytest

from learning.backtest import CostModel
from learning.wave.optimizer.regime import History, Minimum
from learning.store import LearningStore
from learning.trade_optimizer import Walk, main, run
from learning.wave.entry import Limits
from learning.wave.metrics import DAY
from tests.test_optimizer_entry import BAR, T, tape
from tests.test_wave_lab import database


def sample(index, loss=False):
    case = tape()
    shift = index * DAY
    ctx = json.loads(case.row["wave_context_json"])
    ctx.update(
        cutoff=T + shift, shadow_blocks=[], ledger_ok=True, pending_gap=False, settings_sha256="unit"
    )
    case.row.update(
        signal_time_ms=ctx["cutoff"],
        signal_decided_at_ms=T + shift + 2000,
        fill_eligible_at_ms=T + shift + 2000,
        strategy_type="WAVE",
        paper_trade_id=f"test{index}",
        trend_regime="TREND_UP",
        volatility_regime="NORMAL_VOL",
        wave_context_json=json.dumps(ctx),
    )
    for bar in case.bars:
        bar["event_time_ms"] += shift
    if loss:
        case.bars[2]["low"] = 98.5
    else:
        case.bars[2]["high"] = 103.0
    return case


def mini(tmp_path):
    tracker = NS(store=LearningStore(str(tmp_path / "cost.db")), cost_model=CostModel(1, 1, 0))
    hist = History(Minimum(2, 2, 2, 2, 2, 2))
    return Walk(tracker, limits=Limits(), mode="retest", matrix=True, early=False, history=hist)


def test_chronological_selection_before_fill_and_frozen_holdout(tmp_path):
    signatures = []
    for loss in (False, True):
        walk = mini(tmp_path)
        for i in range(4):
            case = sample(i, loss and i >= 2)
            walk.process(case, case, T + i * DAY + 12 * BAR, train=i < 2, score=i >= 2)
            if i == 1:
                walk.flush(T + 2 * DAY)
        assert len(walk.history.stats) == 36
        assert walk.history.baseline.n == 2
        assert len(walk.details) == 2 and len(walk.selected) == 2
        assert all(p["choice"] and p["trained_through_ms"] < p["decision_ms"] for p in walk.details)
        assert all((p["path"]["net_r"] < 0) == loss for p in walk.details)
        signatures.append([(p["choice"], p["forecast"]) for p in walk.details])
        walk.tracker.store.close()
    assert signatures[0] == signatures[1]


def test_maturity_is_strict_and_warmup_has_no_fills(tmp_path):
    walk = mini(tmp_path)
    now = T + DAY + 2000
    case = sample(0)
    walk.process(case, case, now, train=True, score=True)
    walk.flush(now)
    assert walk.history.baseline.n == 0 and walk.selected[case.key]["reason"] == "warming_up"
    walk.flush(now + 1)
    assert walk.history.baseline.n == 1


def test_readonly_snapshot_and_minute_coverage(tmp_path):
    path = database(tmp_path)
    opts = {"strategy": "swing-v1", "policy": "confirmed-partial-v1", "as_of_ms": 10**13, "detail": True}
    with closing(sqlite3.connect(path)) as c, c:
        row = c.execute("SELECT signal_time_ms FROM paper_trades").fetchone()
        ctx = {
            "timeframe": "15m",
            "cutoff": row[0],
            "atr": 1.0,
            "shadow_blocks": [],
            "ledger_ok": True,
            "pending_gap": False,
            "settings_sha256": "unit",
            "optimizer": {"version": 1, "trend_4h": 70},
        }
        c.execute(
            "UPDATE paper_trades SET wave_context_json=?,trend_regime='TREND_UP',volatility_regime='NORMAL_VOL'",
            (json.dumps(ctx),),
        )
    before = hashlib.sha256(path.read_bytes()).digest()
    report = run(path, **opts)
    assert report["paired_setups"] == report["coverage"]["verified"] == 1
    assert report["status"] == "insufficient_data" and not report["auto_promote"]
    assert report["book"]["funded"] == 0 and report["baseline_book"]["funded"] == 1
    assert not report["parity"]["discrepancies"]
    assert run(path, mode="mtf", **opts)["unavailable"] == {"missing_1m_tape": 1}
    assert run(path, holdout=True, **opts)["paired_setups"] == 0
    assert hashlib.sha256(path.read_bytes()).digest() == before
    json.dumps(report, allow_nan=False)


def test_cli_no_samples(tmp_path, capsys, monkeypatch):
    path = tmp_path / "learning.db"
    with pytest.raises(FileNotFoundError):
        run(path)
    with closing(LearningStore(str(path))):
        pass
    monkeypatch.setattr("sys.argv", ["lab", str(path), "--matrix", "--early", "--holdout"])
    main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["training"]["ready"] is False and summary["paired_setups"] == 0
    assert summary["config"]["full_matrix"] and summary["config"]["early"]
    with pytest.raises(ValueError):
        run(path, daily_cost_usdt=float("nan"))


def test_minute_horizon_gaps_and_late_import(tmp_path):
    from learning.wave.optimizer.entry import MINUTE, fine_case
    from learning.trade_optimizer import horizon

    case = sample(0)
    with closing(LearningStore(str(tmp_path / "minutes.db"))) as store, store._connect() as conn:
        values = [
            (
                "binance",
                case.row["symbol"],
                "1m",
                T + i * MINUTE,
                100.0,
                101.0,
                99.0,
                100.0,
                50.0,
                T + 2 * DAY,
            )
            for i in range(len(case.bars) * 15)
        ]
        conn.executemany("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)", values)
        full = fine_case(conn, case)
        assert len(full.bars) == 180 and full.row["time_stop_bars"] == 180
        assert horizon(conn, full) == T + 2 * DAY
        conn.execute("DELETE FROM bars WHERE event_time_ms=?", (T + 9 * MINUTE,))
        assert fine_case(conn, case) is None


def test_one_position_per_symbol_and_disposable_minute_marks(tmp_path):
    from learning.wave.book import new_book, simulate
    from learning.wave.replay import Case, replay
    from learning.wave.risk import WindowConfig
    from tests.contract_rules import for_contract
    from tests.test_p05_partial_quantity import RULES
    from tests.test_wave_replay import sample as seed

    with closing(LearningStore(str(tmp_path / "marks.db"))) as store:
        tracker, case = seed(store)
        case.row.update(
            decision_bid_depth=1e6,
            decision_ask_depth=1e6,
            max_leverage_at_signal=20,
            exchange_rules_json=json.dumps(for_contract(RULES, case.row["symbol"])),
            partial_tp_fraction=0.0,
        )
        with store._connect() as conn:
            source = dict(conn.execute("SELECT * FROM paper_trades").fetchone())
            source.update(paper_trade_id="second", signal_time_ms=T + 1)
            conn.execute(
                f"INSERT INTO paper_trades ({','.join(source)}) VALUES ({','.join('?' for _ in source)})",
                list(source.values()),
            )
            for i in range(12):
                b = case.bars[i]
                conn.execute(
                    "INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "binance",
                        case.row["symbol"],
                        "1m",
                        T + i * 60000,
                        b["open"],
                        b["high"],
                        b["low"],
                        b["close"],
                        10,
                        T,
                    ),
                )
        cases = [
            Case(
                dict(case.row, paper_trade_id=key, timeframe="1m"),
                [dict(b, event_time_ms=T + i * 60000) for i, b in enumerate(case.bars)],
                60000,
            )
            for key in (case.key, "second")
        ]
        paths = {x.key: replay(tracker, x, "E0") for x in cases}
        result = simulate(
            new_book(tracker), tracker, cases, paths, "optimizer", Limits(), WindowConfig(), 0.0
        )
        assert result["counts"]["symbol_already_open"] == 1 and result["funded"] == 1
        assert result["reconciled"] and result["max_entry_risk_pct"] <= 1 and result["status"] == "shadow"
        with store._connect() as conn:
            assert [r[0] for r in conn.execute("SELECT DISTINCT timeframe FROM paper_trades")] == ["15m"]

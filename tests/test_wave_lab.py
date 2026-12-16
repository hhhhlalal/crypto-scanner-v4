import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from learning.store import LearningStore
from learning.wave_book import new_book, simulate
from learning.wave_lab import main, run
from learning.wave_metrics import DAY, bootstrap, compare
from learning.wave_replay import VARIANTS, Case, Limits, replay
from learning.wave_risk import WindowConfig
from learning.wave_snapshot import split
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import RULES
from tests.test_vps_snapshot import GRACE, IV, NOW, _tracker, bars, scan
from tests.test_wave_replay import T, sample


def database(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    scan(tracker, NOW + GRACE, NOW + 5000)
    bars(tracker, 60)
    tracker.store.close()
    return tmp_path / "paper.db"


def report(path, **kwargs):
    return run(path, strategy="swing-v1", policy="confirmed-partial-v1", as_of_ms=NOW + 100 * IV, **kwargs)


def test_snapshot_roundtrip_no_mutation_and_same_pair_denominator(tmp_path):
    db = database(tmp_path)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    first = report(db, walk=True, detail=True, daily_cost_usdt=0.1)
    assert first == report(db, walk=True, detail=True, daily_cost_usdt=0.1)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert first["coverage"]["verified"] == first["training"]["walk"]["eligible_rows"] == 1
    assert not first["auto_promote"] and first["status"] == "insufficient_data"
    assert not first["parity"]["discrepancies"]
    results = first["variants"]
    assert set(results) == set(VARIANTS)
    assert results["E0"]["book"]["reconciled"] and results["E0"]["book"]["funded"] == 1
    assert results["E0"]["book"]["max_entry_risk_pct"] <= 1
    assert results["E0"]["book"]["after_opex_usdt"] < results["E0"]["book"]["net_usdt"]
    assert results["E2"]["paired_setups"] == 0 and results["E2"]["unknown"] == 1
    assert results["E2"]["strategy"]["net_r_per_setup"] is None
    assert results["rr"]["strategy"]["setups"] == results["rr"]["baseline"]["setups"] == 1
    assert results["E0"]["paired"]["bootstrap"]["ci95"] is None
    assert results["E0"]["breakdown"]["signal_to_fill_minutes"]["30-60"]["fills"] == 1
    json.dumps(first, allow_nan=False)


@pytest.mark.parametrize(
    "statement,reason",
    [
        ("UPDATE paper_signal_decisions SET swing_bar_status=NULL", "unknown_legacy"),
        ("UPDATE paper_trades SET entry_touch_time_ms=signal_time_ms", "early_event"),
        ("UPDATE paper_trades SET fill_eligible_at_ms=NULL", "clock_mismatch"),
        ("UPDATE paper_signal_decisions SET side='SHORT'", "decision_mismatch"),
        ("UPDATE paper_trades SET decision_spread_bps=NULL", "missing_decision_spread"),
        (
            "DELETE FROM bars WHERE event_time_ms=(SELECT signal_time_ms FROM paper_trades)+18000000",
            "missing_or_invalid_bars",
        ),
        ("UPDATE paper_trades SET status='OPEN'", "not_terminal"),
        ("UPDATE paper_trades SET status='NO_FILL_EXPIRED'", "inconsistent_events"),
    ],
)
def test_unknown_data_never_turn_into_zero_utility(tmp_path, statement, reason):
    db = database(tmp_path)
    with closing(sqlite3.connect(db)) as c, c:
        c.execute(statement)
    result = report(db, variants=["E0"])
    assert result["coverage"]["excluded"] == {reason: 1}
    assert result["variants"]["E0"]["strategy"]["net_r_per_setup"] is None


def test_empty_cli_and_bad_path(tmp_path, monkeypatch, capsys):
    path = tmp_path / "snapshot.db"
    with pytest.raises(FileNotFoundError):
        run(path)
    with closing(LearningStore(str(path))):
        pass
    monkeypatch.setattr("sys.argv", ["lab", str(path), "--walk", "--variants", "E3", "--net-rr", "1.8"])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["training"]["walk"]["status"] == "insufficient_data"
    assert result["config"]["limits"]["net_rr"] == 1.8
    assert result["variants"]["E0"]["strategy"]["setups"] == 0


def test_same_time_settlement_precedes_subsequent_fills_and_sizing_replays(tmp_path):
    store = LearningStore(str(tmp_path / "test.db"))
    cases = []
    for i, side in enumerate(("SHORT", "SHORT", "LONG")):
        tracker, case = sample(
            store, side, symbol=f"COIN{i}/USDT", start=T + (0 if not i else 2 * IV), wins=False
        )
        case.row.update(
            decision_bid_depth=1e6,
            decision_ask_depth=1e6,
            max_leverage_at_signal=20,
            exchange_rules_json=json.dumps(for_contract(RULES, case.row["symbol"])),
        )
        cases.append(case)
    book = new_book(tracker)
    paths = {case.key: replay(tracker, case, "E0") for case in cases}

    def simulate_variant(name):
        return simulate(book, tracker, cases, paths, name, Limits(), WindowConfig(stop_count=1), 0.0)

    base = simulate_variant("E0")
    assert base["funded"] == 3
    alt = simulate_variant("cooldown")
    assert alt["counts"]["cooldown_block"] == 1 and alt["funded"] == 2
    assert alt["net_usdt"] > base["net_usdt"]
    assert base == simulate_variant("E0")
    with store._connect() as c:
        assert c.execute("SELECT COUNT(*) FROM paper_portfolio_positions").fetchone()[0] == 0


def test_holdout_preserves_ties_and_purges_overlap():
    cases = [
        Case({"signal_time_ms": i * DAY, "signal_decided_at_ms": i * DAY + 1}, [1, 2], DAY)
        for i in range(20)
        for _ in range(2)
    ]
    train, cut = split(cases, False)
    hold, _ = split(cases, True)
    assert len(hold) == 6 and len(train) == 30
    assert all(c.row["signal_time_ms"] + 2 * DAY < cut for c in train)
    assert all(c.row["signal_decided_at_ms"] >= cut for c in hold)


def test_paired_utc_bootstrap_preserves_no_fill_and_fully_correlated_symbols():
    base = {
        i: {
            "decision_ms": (i // 2) * DAY,
            "fill_time_ms": 1,
            "net_r": (-1 if i % 2 else 1),
            "plan_status": "SL" if i % 2 else "TP1",
        }
        for i in range(20)
    }
    variant = {
        i: dict(x, net_r=0, fill_time_ms=None, plan_status="SKIP") if i % 2 else x for i, x in base.items()
    }
    result = compare(base, variant)
    assert result["avoided_losers"] == 10 and result["missed_winners"] == 0
    assert result["bootstrap"]["ci95"]["delta_r_per_setup"] == [0.5, 0.5]
    assert result["bootstrap"]["ci95"]["payoff"] is None
    with pytest.raises(ValueError):
        bootstrap(base, {})


def test_health_experiment_records_missing_clock_without_stopping_original(tmp_path):
    result = report(database(tmp_path), variants=["health"])
    assert result["variants"]["E0"]["book"]["funded"] == 1
    health = result["variants"]["health"]
    assert health["paired"]["reasons"] == {"health_server_clock_unverified": 1}
    assert health["book"]["funded"] == 0 and health["book"]["reconciled"]


def test_health_evidence_detects_stale_gaps_and_mismatched_ledger():
    from types import SimpleNamespace as NS

    from learning.wave_health import evidence

    state = {"ledger_ok": True, "pending_gap": False, "settings_sha256": "ok"}
    clock = {"accepted": True, "sampled_at_ms": NOW, "offset_ms": 5}
    report = NS(valid=True, last_close_ms=NOW, missing_intervals=0)
    bundle = NS(quality_reports={"15m": report})
    assert not evidence(state, clock, bundle, "15m", NOW, NOW + 10)["shadow_blocks"]
    report.missing_intervals = 2
    state.update(ledger_ok=False, pending_gap=True)
    assert evidence(state, clock, bundle, "15m", NOW, NOW + DAY)["shadow_blocks"] == [
        "ledger_unverified",
        "unresolved_gap",
        "server_clock_stale_or_skewed",
        "entry_frame_unverified",
    ]


def test_daily_cost_includes_empty_days_only_with_scan_evidence(tmp_path):
    from types import SimpleNamespace as NS

    from learning.wave_health import BUCKET, record_interval
    from learning.wave_metrics import covered_days, daily_comparison

    case = Case(
        {
            "signal_time_ms": DAY,
            "signal_decided_at_ms": DAY,
            "exchange": "binance",
            "strategy_version": "s",
            "policy_version": "p",
        },
        [1] * 12,
        DAY,
    )
    with closing(LearningStore(str(tmp_path / "health.db"))) as store:
        market = {"BTC": NS(quality_reports={"15m": NS(valid=True)})}
        for i in [*range(96), 95]:
            record_interval(
                store, "binance", "s", "p", DAY + i * BUCKET, {"accepted": True}, market, "15m", {}
            )
        assert covered_days(store, [case]) == {1}
    book = {"closed_by_id": {}, "pnl_by_id": {}}
    partial = daily_comparison([case], {1}, book, book, 0.25)
    assert partial["uncovered_days"] == 11 and partial["ci95"] is None
    daily = daily_comparison([case], set(range(1, 13)), book, book, 0.25)
    assert daily["ci95"] == {"after_opex_usdt": [-0.25, -0.25], "delta_usdt": [0.0, 0.0]}

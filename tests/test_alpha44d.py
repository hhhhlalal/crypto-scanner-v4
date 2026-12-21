"""G0 integration uses temporary archives, a fake clock and no external services."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace

import pytest

from learning.capture import paper_observer
from learning.paper_lab import aa, g0, g0_registry, registry, trial
from learning.paper_lab.g0_report import COMPARISONS, QUALITY, blinded, feasibility
from learning.paper_lab.journal import DAY
from learning.paper_lab.opportunities import FIELDS
from tests.test_alpha44a import metrics
from tests.test_paper_lab import NOW, POLICY, STRATEGY, database, journal
from tests.test_vps_snapshot import IV, _tracker

START = NOW // DAY * DAY


@pytest.fixture
def lab(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=START - 1)
    monkeypatch.setattr(registry, "now_ms", lambda: clock.now)
    monkeypatch.setenv("PAPER_REVIEW_REGISTRY", str(tmp_path / "registry.db"))
    source = {
        "strategy": STRATEGY,
        "policy": POLICY,
        "commit": "a" * 40,
        "settings": "s",
    }
    monkeypatch.setattr(trial, "configuration", lambda: source.copy())
    monkeypatch.setattr(
        aa, "identity", lambda: {"commit": source["commit"], "configuration": "test"}
    )
    off, on = metrics(20), metrics(21)
    for row in (off, on):
        row["cycles"] = 97
        for group in row["groups"].values():
            group.update(n=97, p50=group["p95"], p99=group["p95"])
    report = dict(
        aa.assess(off, on, [], []),
        version=aa.VERSION,
        source=source,
        identity=aa.identity(),
        created_ms=clock.now,
        baseline=off,
        observed=on,
        journal_sha256="d" * 64,
    )
    receipt = {"report": report, "sha256": trial.digest(report)}
    lock = tmp_path / "g0.json"

    def register(budget=30):
        key = g0.register(lock, receipt, START, budget)["sha256"]
        clock.now = START + 61 * DAY
        return key

    return SimpleNamespace(register=register, receipt=receipt, lock=lock, clock=clock)


def test_registration_snapshot_and_blind_boundaries(tmp_path, lab, monkeypatch):
    bad = deepcopy(lab.receipt)
    bad["report"]["status"] = "collect"
    bad["sha256"] = trial.digest(bad["report"])
    with pytest.raises(ValueError, match="A/A"):
        g0.register(lab.lock, bad, START)
    for start, budget in ((START + 1, 30), (START - DAY, 30), (START, 29), (START, 61)):
        with pytest.raises(ValueError, match="midnight"):
            g0.register(lab.lock, lab.receipt, start, budget)
    assert not lab.lock.exists()
    key = lab.register()
    p = g0.load(lab.lock, key)
    assert p["milestones"] == [14, 28, 30]
    assert p["aa_sha256"] == lab.receipt["sha256"]
    with pytest.raises(ValueError, match="Overlapping"):
        registry.reserve(
            {"terms": {"start_ms": START - 1, "end_ms": START + 1}, "sha256": "another"}
        )
    with pytest.raises(ValueError, match="v1"):
        trial.load(lab.lock, key)
    with pytest.raises(ValueError, match="G0"):
        registry.claim(key, "v1")
    with pytest.raises(ValueError, match="G0"):
        registry.finish(key, 0, {})
    with pytest.raises(ValueError, match="checkpoint"):
        g0.review(lab.lock, key, 28)
    lab.clock.now = START + 14 * DAY - 1
    with pytest.raises(ValueError, match="premature"):
        g0.review(lab.lock, key, 14)
    assert registry.protected()
    monkeypatch.setattr(g0, "program_hash", lambda: "other")
    with pytest.raises(ValueError, match="changed"):
        g0.load(lab.lock, key)
    p["budget_days"] = 60
    lab.lock.write_text(json.dumps({"terms": p, "sha256": key}))
    with pytest.raises(ValueError, match="mismatch"):
        g0.load(lab.lock, key)


def test_race_and_expired_worker_cannot_publish(lab):
    key = lab.register()
    barrier = Barrier(2)

    def concurrent():
        barrier.wait(timeout=10)
        try:
            return g0_registry.claim(key, 14, "same")
        except ValueError as exc:
            assert "in progress" in str(exc)
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: concurrent(), range(2))) == [0, 1]
    lab.clock.now += registry.LEASE_MS
    with pytest.raises(ValueError, match="Different"):
        g0_registry.claim(key, 14, "another")
    assert g0_registry.claim(key, 14, "same") == 2
    with pytest.raises(ValueError, match="lost"):
        g0_registry.finish(key, 1, {})
    g0_registry.abort(key)
    with pytest.raises(ValueError, match="lost"):
        g0_registry.finish(key, 2, {})
    assert registry.result(key)["reason"] == "operator_stop"
    with pytest.raises(ValueError, match="closed"):
        g0.review(lab.lock, key, 14)
    with pytest.raises(ValueError, match="Protected"):
        registry.guard_replay(START, START + DAY)
    registry.guard_replay(START - DAY, START)


def test_end_to_end_missing_evidence_stops_without_exposing_results(
    tmp_path, lab, capsys
):
    db = database(tmp_path)
    journal(tmp_path, db)
    key = lab.register()
    args = [
        "review",
        "--lock",
        str(lab.lock),
        "--digest",
        key,
        "--day",
        "14",
        "--db",
        str(db),
        "--journal",
        str(tmp_path / "observed.db"),
    ]
    assert g0.main(args) == 3
    result = json.loads(capsys.readouterr().out)
    assert "incomplete_observations" in result["scenarios"]["base"]["issues"]
    assert "pairs" not in json.dumps(result)
    assert "price" not in json.dumps(result)
    assert result == registry.result(key) == g0.review(lab.lock, key, 14)
    with pytest.raises(ValueError, match="closed"):
        g0.review(lab.lock, key, 28)


def quiet_window(tmp_path):
    """Every scan is present. A zero opportunity day should be distinguishable from a gap."""
    tracker = _tracker(tmp_path, 0.5)
    tracker.store.close()
    db = tmp_path / "paper.db"
    obs = tmp_path / "journal.db"
    scope = f"binance:{STRATEGY}:{POLICY}:15m"
    stamps = range(START, START + 28 * DAY, IV)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany(
            "INSERT INTO wave_scan_intervals VALUES(?,?,?,?)",
            (("binance", STRATEGY, POLICY, t) for t in stamps),
        )
    with closing(sqlite3.connect(obs)) as conn, conn:
        conn.execute(f"PRAGMA application_id={paper_observer.APP}")
        conn.execute(
            "CREATE TABLE observations(kind,id,stamp,payload,PRIMARY KEY(kind,id))"
        )

        def rows():
            for i, t in enumerate(stamps, 1):
                k = f"{scope}:{t}"
                yield (
                    "wave",
                    k,
                    t,
                    json.dumps(
                        {"scan_id": k, "scope": scope, "rows": [], "losses": {}}
                    ),
                )
                yield (
                    "wave_receipt",
                    k,
                    t,
                    json.dumps(
                        {
                            "batch_id": k,
                            "scope": scope,
                            "run": "r",
                            "seq": i,
                            "previous_ms": t - IV if i > 1 else None,
                        }
                    ),
                )
                yield (
                    "cycle",
                    k,
                    t,
                    json.dumps(
                        {
                            "stamp": t,
                            "aa": aa.identity(),
                            "recording": True,
                            "losses": {},
                        }
                    ),
                )
            yield (
                "wave_end",
                "r",
                stamps[-1],
                json.dumps({"scope": scope, "run": "r", "seq": len(stamps)}),
            )

        conn.executemany("INSERT INTO observations VALUES(?,?,?,?)", rows())
    return db, obs


def test_complete_calendar_no_setups_and_immutable_day_30(lab, tmp_path):
    db, obs = quiet_window(tmp_path)
    key = lab.register()
    early = g0.review(lab.lock, key, 14, db, [obs])
    assert early["status"] == "quality_only", early
    assert "pairs" not in json.dumps(early)
    assert registry.protected()
    report = g0.review(lab.lock, key, 28, db, [obs, obs])
    assert report["status"] == "observation"
    daily = report["scenarios"]["stress"]["pairs"]["K2_vs_A"]["daily"]
    assert len(daily) == 28 and not any(r["opportunities"] for r in daily)
    with pytest.raises(ValueError, match="stored"):
        g0.review(lab.lock, key, 30, db, [obs])
    obs.unlink()
    final = g0.review(lab.lock, key, 30)
    assert final["observed_days"] == 28 and final["status"] == "descriptive_only"
    assert registry.result(key) == final
    assert not registry.protected()
    assert g0_registry.history(key) == [early, report, final]
    assert g0.review(lab.lock, key, 28) == report
    with pytest.raises(ValueError, match="Protected"):
        registry.guard_replay(START, START + 1)


def data(day, changed=True):
    scenarios = {}
    for label in ("base", "stress"):
        registration = dict.fromkeys(QUALITY, 0)
        registration.update(
            in_scope_total=1, eligible=1, verified=1, wave_batches=day * 96
        )
        pairs = {}
        for name in COMPARISONS:
            totals = dict.fromkeys(FIELDS, 0)
            totals.update(
                opportunities=1,
                registered=1,
                comparable=1,
                control_funded=1,
                both_funded=1,
                candidate_funded=1,
                secret="price",
            )
            if name == "K2_vs_A" and changed:
                totals.update(
                    changed_action=1,
                    lost_funding=1,
                    both_funded=0,
                    candidate_funded=0,
                    cost_limit=1,
                )
            daily = [
                dict(
                    totals if i == 0 else dict.fromkeys(FIELDS, 0), day=START // DAY + i
                )
                for i in range(day)
            ]
            pairs[name] = {"totals": totals, "daily": daily, "net_usdt": 99}
        scenarios[label] = {
            "registration": registration,
            "pairs": pairs,
            "issues": [],
            "pnl": -100,
        }
    return {"scenarios": scenarios}


def test_strict_export_and_no_winner_selection():
    raw = data(28)
    clean = blinded(raw, START, 28)
    for forbidden in ("secret", "price", "net_usdt", "pnl", "winner"):
        assert forbidden not in json.dumps(clean)
    assert feasibility(clean["scenarios"], True)["status"] == "manual_design_review"
    raw["scenarios"]["stress"] = data(28, False)["scenarios"]["stress"]
    assert (
        feasibility(blinded(raw, START, 28)["scenarios"], True)["status"]
        == "descriptive_only"
    )
    raw["scenarios"]["base"]["issues"] = ["secret"]
    assert blinded(raw, START, 28)["scenarios"]["base"]["issues"] == [
        "invalid_evidence"
    ]
    row = raw["scenarios"]["base"]["pairs"]["K2_vs_A"]["daily"][0]
    row["changed_exit"] = "secret"
    with pytest.raises(ValueError, match="counts"):
        blinded(raw, START, 28)
    row["changed_exit"] = 1
    with pytest.raises(ValueError, match="totals"):
        blinded(raw, START, 28)


def test_precommitted_budget_and_prefix_mutation(lab, tmp_path, monkeypatch):
    db, obs = quiet_window(tmp_path)
    key = lab.register(60)
    monkeypatch.setattr(
        g0, "probe", lambda store, j, s, start, end, e: data((end - start) // DAY)
    )
    for day in (14, 28):
        g0.review(lab.lock, key, day, db, [obs])
    assert g0.review(lab.lock, key, 30)["status"] == "continue_precommitted"
    assert registry.protected()
    with pytest.raises(ValueError, match="checkpoint"):
        g0.review(lab.lock, key, 45, db, [obs])
    with closing(sqlite3.connect(obs)) as conn, conn:
        conn.execute("DELETE FROM observations WHERE kind='wave' AND stamp=?", (START,))
    result = g0.review(lab.lock, key, 60, db, [obs])
    assert result["status"] == "stop" and result["reason"] == "journal_changed"


def test_changed_cycle_configuration_even_on_zero_decision_day(lab, tmp_path):
    db, obs = quiet_window(tmp_path)
    key = lab.register()
    payload = {
        "stamp": START,
        "recording": True,
        "losses": {"write": 1},
        "aa": {"commit": "other"},
    }
    with closing(sqlite3.connect(obs)) as conn, conn:
        conn.execute(
            "UPDATE observations SET payload=? WHERE kind='cycle' AND stamp=?",
            (json.dumps(payload), START),
        )
    result = g0.review(lab.lock, key, 14, db, [obs])
    assert result["status"] == "stop"
    assert result["scenarios"]["base"]["issues"] == [
        "different_source",
        "observation_losses",
    ]


def test_budget_is_final_and_history_reexports_without_inputs(
    lab, tmp_path, monkeypatch, capsys
):
    db, obs = quiet_window(tmp_path)
    key = lab.register(45)
    monkeypatch.setattr(
        g0, "probe", lambda store, j, s, start, end, e: data((end - start) // DAY)
    )
    for day in (14, 28, 30, 45):
        args = () if day == 30 else (db, [obs])
        result = g0.review(lab.lock, key, day, *args)
    assert result["status"] == "manual_design_review"
    assert result["auto_promote"] is False and result["observed_days"] == 45
    assert g0.main(["history", "--digest", key]) == 0
    history = json.loads(capsys.readouterr().out)["history"]
    assert [r["day"] for r in history] == [14, 28, 30, 45]
    assert not any(k in json.dumps(history) for k in ("net_usdt", "pnl", "secret"))
    with pytest.raises(ValueError, match="closed"):
        g0.review(lab.lock, key, 60)

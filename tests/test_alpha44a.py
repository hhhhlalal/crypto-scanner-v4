import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab import aa


def metrics(ms, n=20):
    return {
        "first_ms": 1,
        "last_ms": aa.DAY + 1,
        "issues": [],
        "groups": {"zero:10": {"n": n, "p95": ms}},
    }


@pytest.mark.parametrize(
    "on,n,expected", [(110, 20, "ready"), (110.01, 20, "stop"), (500, 19, "collect")]
)
def test_latency_boundary(on, n, expected):
    result = aa.assess(metrics(100), metrics(on, n), [], [])
    assert result["status"] == expected
    assert not result["auto_promote"]


def test_never_pool_missing_load_and_stop_beats_short():
    off, on = metrics(50), metrics(20)
    on["groups"]["other:75"] = on["groups"].pop("zero:10")
    assert len(aa.assess(off, on, [], [])["insufficient"]) == 2
    assert aa.assess(off, on, ["paper_trades"], [])["status"] == "stop"
    on["issues"] = ["observer_loss"]
    assert aa.assess(off, on, [], [])["status"] == "stop"
    off["last_ms"] -= 1
    assert aa.assess(off, metrics(40), [], [])["insufficient"] == ["baseline"]


def test_full_journals_and_evidence_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(
        aa.trial, "configuration", lambda: {"strategy": "x", "policy": "y"}
    )
    monkeypatch.setattr(aa, "functional", list)
    monkeypatch.setattr(aa.registry, "guard", lambda *_: None)
    base, observed, paper = [
        tmp_path / name for name in ("baseline", "observed", "paper")
    ]
    start = 10 * aa.DAY
    scope = f"{aa.EXCHANGE.exchange_id}:x:y:15m"
    for n in range(97):
        stamp = start + n * aa.BUCKET
        for path in (base, observed):
            observer.write(
                path,
                "cycle",
                str(stamp),
                stamp,
                {
                    "phases": {"total": 100},
                    "symbols": 20,
                    "aa": aa.identity(),
                    "recording": path == observed,
                    "stamp": stamp,
                    "losses": {},
                },
            )
        key = f"{scope}:{stamp}"
        observer.write(
            observed,
            "wave",
            key,
            stamp + 1,
            {"scan_id": key, "scope": scope, "losses": {}, "rows": []},
            trace={
                "scope": scope,
                "run": "r",
                "seq": n + 1,
                "previous_ms": stamp - aa.BUCKET + 1 if n else None,
            },
        )
    observer.write(
        observed, "wave_end", "r", stamp + 1, {"scope": scope, "run": "r", "seq": 97}
    )
    with closing(sqlite3.connect(paper)) as db, db:
        db.execute(
            "CREATE TABLE wave_scan_intervals(exchange,strategy,policy,bucket_ms)"
        )
        db.execute(
            "INSERT INTO wave_scan_intervals VALUES (?,'x','y',?)",
            (aa.EXCHANGE.exchange_id, start),
        )
    result = aa.check(base, observed, paper, stamp + 5)
    assert aa.verify(result, stamp + 6) == result["sha256"]
    edited = deepcopy(result)
    edited["report"]["groups"] = {}
    with pytest.raises(ValueError):
        aa.verify(edited, stamp + 6)
    with closing(sqlite3.connect(observed)) as db, db:
        db.execute(
            "DELETE FROM observations WHERE kind='wave' AND stamp=?", (start + 1,)
        )
    assert aa.check(base, observed, paper, stamp + 5)["report"]["status"] == "stop"
    with pytest.raises(ValueError):
        aa.check(base, base, paper, stamp + 5)


def test_mixed_mode_and_bad_duration(tmp_path):
    path = tmp_path / "metrics"
    row = {
        "phases": {"total": 80},
        "symbols": 10,
        "recording": True,
        "stamp": 1,
        "losses": {},
        "aa": aa.identity(),
    }
    observer.write(path, "cycle", "1", 1, row)
    assert "source_or_mode_mismatch" in aa.read_cycles(path, False, 10)["issues"]
    observer.write(path, "cycle", "2", 2, dict(row, stamp=2, phases={"total": 0}))
    with pytest.raises(ValueError):
        aa.read_cycles(path, True, 10)

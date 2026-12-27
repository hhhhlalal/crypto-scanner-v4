import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from learning.capture import paper_observer as observer
from learning.paper_lab import aa


def metrics(ms, n=97, *, recording=False):
    def group(key):
        return {
            "n": n, "p50": ms, "p95": ms, "p99": ms,
            "cache_mismatches": 0,
            "loads": [[100, n, n if key == "first" else 0]],
            "symbols": dict(n=n, p05=100, p50=100, p95=100),
        }

    run = uuid4().hex
    return {
        "first_ms": 1,
        "last_ms": aa.DAY + 1,
        "startup_ms": ms,
        "run_id": run,
        "cycle_sequence": list(range(1, 2 * n + 1)),
        "cycle_end": dict(aa_run=run, recording=recording, first_ms=1,
                          last_ms=aa.DAY + 1, attempted=2 * n, losses={}),
        "capture_configuration": aa.identity()["configuration"],
        "different_settings": [],
        "candle_close_grace_ms": aa.identity()["candle_close_grace_ms"],
        "cycles": 2 * n,
        "issues": [],
        "symbols": dict(n=2 * n, p05=100, p50=100, p95=100),
        "groups": {key: group(key) for key in ("first", "rest")},
    }


def cycle(stamp, heavy, recording=False, **kwargs):
    return {
        "phases": {"total": 340000 if heavy else 60000},
        "symbols": 100,
        "aa": aa.identity(),
        "aa_run": ("a" if recording else "b") * 32,
        "recording": recording,
        "stamp": stamp,
        "losses": {},
        "ta_cache": {"total": 100, "reused": 50 if heavy else 51},
        **kwargs,
    }


def write(path, row):
    stamp = row["stamp"]
    observer.write(path, "cycle", str(stamp), stamp, row)


@pytest.mark.parametrize("key", ["first", "rest"])
@pytest.mark.parametrize(
    "on,n,expected", [(110, 20, "ready"), (110.01, 20, "stop"), (500, 19, "collect")]
)
def test_latency_boundary(key, on, n, expected):
    off, arm = metrics(100, 20), metrics(100, 20)
    arm["groups"][key] = metrics(on, n)["groups"][key]
    result = aa.assess(off, arm, [], [])
    assert result["status"] == expected
    assert not result["auto_promote"]


@pytest.mark.parametrize("missing", ["baseline", "observed", "both"])
def test_missing_group_and_stop_beats_short(missing):
    off, on = metrics(100), metrics(100)
    for side, arm in (("baseline", off), ("observed", on)):
        if missing in (side, "both"):
            del arm["groups"]["rest"]
    result = aa.assess(off, on, [], [])
    assert result["status"] == "collect"
    assert result["insufficient"] == ["rest"]
    assert aa.assess(off, on, ["paper_trades"], [])["status"] == "stop"
    on["groups"]["first"]["p95"] = 111
    assert aa.assess(off, on, [], [])["status"] == "stop"
    on["issues"] = ["observer_loss"]
    assert "observer_loss" in aa.assess(off, on, [], [])["blockers"]
    off = metrics(50)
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
    start = 10 * aa.DAY + aa.identity()["candle_close_grace_ms"]
    scope = f"{aa.EXCHANGE.exchange_id}:x:y:15m"
    for n in range(97):
        stamp = start + n * aa.BUCKET
        for path in (base, observed):
            write(path, cycle(stamp, True, path == observed, cycle_seq=2*n+1))
            if n < 96:
                write(path, cycle(stamp + 400000, False, path == observed, cycle_seq=2*n+2))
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
    for path in (base, observed):
        run = cycle(start, True, path == observed)["aa_run"]
        observer.write(path, "cycle_end", run, stamp, dict(
            aa_run=run, recording=path == observed, first_ms=start,
            last_ms=stamp, attempted=193, losses={}, settings=aa.setting_hashes(),
        ))
    with closing(sqlite3.connect(paper)) as db, db:
        db.execute(
            "CREATE TABLE wave_scan_intervals(exchange,strategy,policy,bucket_ms)"
        )
        db.execute(
            "INSERT INTO wave_scan_intervals VALUES (?,'x','y',?)",
            (aa.EXCHANGE.exchange_id, start // aa.BUCKET * aa.BUCKET + aa.BUCKET),
        )
    result = aa.check(base, observed, paper, stamp + 5)
    assert result["report"]["status"] == "ready", result["report"]["blockers"]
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
    row = cycle(1, True, True)
    observer.write(path, "cycle", "1", 1, row)
    assert "source_or_mode_mismatch" in aa.read_cycles(path, False, 10)["issues"]
    observer.write(path, "cycle", "2", 2, dict(row, stamp=2, phases={"total": 0}))
    with pytest.raises(ValueError):
        aa.read_cycles(path, True, 10)


@pytest.mark.parametrize("offset,first", [(1999, False), (2000, True), (2001, True)])
def test_grace_boundary(tmp_path, monkeypatch, offset, first):
    monkeypatch.setattr(aa, "identity", lambda: {"candle_close_grace_ms": 2000})
    path = tmp_path / "clock"
    mark = 2 * aa.BUCKET
    write(path, cycle(mark - 100000, True))
    write(path, cycle(mark + offset, first))
    arm = aa.read_cycles(path, False, mark + 3000)
    assert arm["groups"]["first"]["n"] == 1 + first
    assert all(g["cache_mismatches"] == 0 for g in arm["groups"].values())


def test_early_light_then_heavy_and_cold_start(tmp_path, monkeypatch):
    monkeypatch.setattr(aa, "identity", lambda: {"candle_close_grace_ms": 2000})
    monkeypatch.setattr(aa, "legacy_identity", aa.identity)
    path = tmp_path / "clock"
    mark = 4 * aa.BUCKET
    write(path, cycle(mark - 1100000, True, phases={"total": 990000}))
    write(path, cycle(mark - 105000, True))
    write(path, cycle(mark + 195, False))
    write(path, cycle(mark + 63000, True))
    arm = aa.read_cycles(path, False, mark + 64000, archived_v2=True)
    assert arm["startup_ms"] == arm["groups"]["first"]["p95"] == 990000
    assert arm["groups"]["first"]["n"] == 3
    assert arm["groups"]["rest"]["n"] == 1
    assert arm["groups"]["rest"]["p95"] == 60000
    assert arm["issues"] == []
    assert all(g["cache_mismatches"] == 0 for g in arm["groups"].values())


@pytest.mark.parametrize("offsets", [(-1, 900001), (1, 900002)])
def test_raw_and_effective_gaps(tmp_path, monkeypatch, offsets):
    monkeypatch.setattr(aa, "identity", lambda: {"candle_close_grace_ms": 2})
    path = tmp_path / "gap"
    for offset in offsets:
        write(path, cycle(aa.DAY + offset, True))
    arm = aa.read_cycles(path, False, 2 * aa.DAY)
    assert "unobserved_interval" in arm["issues"]


@pytest.mark.parametrize("side", ["baseline", "observed"])
@pytest.mark.parametrize("key", ["first", "rest"])
@pytest.mark.parametrize("count", [1, 2])
def test_crosscheck_by_side_and_group(tmp_path, side, key, count):
    path = tmp_path / "cache"
    recording = side == "observed"
    for i in range(50):
        stamp = aa.DAY + i * aa.BUCKET + aa.identity()["candle_close_grace_ms"]
        for kind, offset in (("first", 0), ("rest", 400000)):
            label = kind == "first"
            wrong = i < count and key == kind
            write(path, cycle(stamp + offset, label ^ wrong, recording, aa=aa.legacy_identity()))
    arm = aa.read_cycles(path, recording, 2 * aa.DAY, archived_v2=True)
    assert arm["groups"][key]["cache_mismatches"] == count
    assert arm["groups"][key]["n"] == 50
    # Isolate the cache boundary from the duration gate.
    arm["last_ms"] = arm["first_ms"] + aa.DAY
    other = deepcopy(arm)
    other["run_id"] = uuid4().hex
    other["groups"][key]["cache_mismatches"] = 0
    off, on = (other, arm) if recording else (arm, other)
    result = aa.assess(off, on, [], [])
    assert result["status"] == ("ready" if count == 1 else "collect")
    expected = [] if count == 1 else [f"cache_mismatch:{side}:{key}"]
    assert result["insufficient"] == expected


@pytest.mark.parametrize("cache", [
    None, {}, {"total": 0, "reused": 0}, {"total": 2, "reused": -1},
    {"total": 2, "reused": 3}, {"total": 2, "reused": False},
    {"total": 1.0, "reused": 0},
])
def test_invalid_cache_is_input_error(tmp_path, cache):
    path = tmp_path / "bad"
    row = cycle(1, True, ta_cache=cache)
    if cache is None:
        del row["ta_cache"]
    write(path, row)
    with pytest.raises(ValueError, match="ta_cache"):
        aa.read_cycles(path, False, 2)


@pytest.mark.parametrize("key", ["first", "rest", "all"])
@pytest.mark.parametrize("reverse", [False, True])
def test_symbol_boundaries_are_symmetric(key, reverse):
    for p, base, limit in (("p05", 100, 2), ("p50", 200, 2), ("p95", 300, 6)):
        if key == "all" and p != "p50":
            continue
        off, on = metrics(100), metrics(100)
        for arm in (off, on):
            for stats in (arm, *arm["groups"].values()):
                stats["symbols"].update(p05=100, p50=200, p95=300)
        selected = on if key == "all" else on["groups"][key]
        selected["symbols"][p] = base + limit
        pair = (on, off) if reverse else (off, on)
        assert aa.assess(*pair, [], [])["status"] == "ready"
        selected["symbols"][p] += 1
        result = aa.assess(*pair, [], [])
        assert result["status"] == "collect"
        assert result["insufficient"] == [f"symbols:{key}:{p}"]


def test_cannot_join_runs_or_reuse_one_process(tmp_path):
    path = tmp_path / "runs"
    write(path, cycle(1, True))
    write(path, cycle(2, False, aa_run=uuid4().hex))
    assert "multiple_startups" in aa.read_cycles(path, False, 2)["issues"]
    arm = metrics(100)
    assert "same_startup" in aa.assess(arm, arm, [], [])["blockers"]


def test_observer_binds_process_and_stable_grace(monkeypatch):
    from config import DATA_QUALITY
    from learning.capture.aa_identity import RUN_ID

    rows = []
    monkeypatch.setattr(observer, "emit", lambda *args: rows.append(args[-1]))
    scanner = SimpleNamespace(collector=None, last_scalp_funnel={}, _paper_ta={"total": 1, "reused": 0})
    result = SimpleNamespace(as_of_ms=1, phase_ms={}, duration_seconds=1, scores=[1], learning_summary={})
    for _ in range(2):
        observer.cycle(result, scanner, 0)
    assert [r["aa_run"] for r in rows] == [RUN_ID, RUN_ID]
    assert rows[0]["aa"] == aa.identity()
    assert rows[0]["aa"]["candle_close_grace_ms"] == DATA_QUALITY.candle_close_grace_ms
    assert rows[0]["ta_cache"] == scanner._paper_ta


def test_rehashed_invalid_receipts(monkeypatch):
    monkeypatch.setattr(aa.trial, "configuration", lambda: {"policy": "test"})
    off, on = metrics(100), metrics(100, recording=True)
    report = dict(
        aa.assess(off, on, [], []), version=aa.VERSION, source=aa.trial.configuration(),
        identity=aa.identity(), created_ms=aa.DAY + 2, baseline=off, observed=on,
        journal_sha256="d" * 64,
    )

    def check(body):
        receipt = {"report": body, "sha256": aa.trial.digest(body)}
        return aa.verify(json.loads(json.dumps(receipt)), aa.DAY + 3)

    assert check(report) == aa.trial.digest(report)
    for field, value in [
        ("version", "paper-aa-v1"),
        ("baseline.cycle_end.attempted", 193),
        ("observed.capture_configuration", "0" * 64),
        ("baseline.different_settings", ["SCANNER.min_quote_volume_usdt"]),
        ("observed.cycle_end.losses", {"write": 1}),
        ("observed.cycle_end.recording", False),
        ("observed.cycle_end.aa_run", off["run_id"]),
        ("observed.cycle_sequence", [True, *range(2, 195)]),
        ("baseline.cycle_sequence", [1, *range(1, 194)]),
        ("identity.candle_close_grace_ms", -1),
        ("baseline.candle_close_grace_ms", -1),
        ("observed.cycles", 195),
        ("baseline.symbols.p50", 101),
        ("baseline.groups.rest.symbols.n", 96),
        ("baseline.groups.rest.symbols.p05", 99),
        ("baseline.groups.rest.symbols.p50", 100.0),
        ("baseline.groups.rest.symbols.p95", 99),
        ("observed.groups.first.n", 98),
        ("observed.groups.first.cache_mismatches", 1),
        ("observed.groups.rest.cache_mismatches", False),
        ("observed.groups.rest.loads", [[100, 97, 98]]),
        ("observed.startup_ms", 0),
        ("auto_promote", True),
    ]:
        edited = deepcopy(report)
        target = edited
        *path, name = field.split(".")
        for part in path:
            target = target[part]
        target[name] = value
        with pytest.raises(ValueError):
            check(edited)
    missing = deepcopy(report)
    del missing["baseline"]["groups"]["rest"]
    with pytest.raises(ValueError):
        check(missing)
    # Consistent aggregates still need the admission rule to run again.
    bad = deepcopy(report)
    group = bad["observed"]["groups"]["rest"]
    group.update(loads=[[100, 97, 2]], cache_mismatches=2)
    with pytest.raises(ValueError):
        check(bad)


def test_replay_error_includes_only_bounded_stderr_tail(monkeypatch):
    stderr = b"discard\n" + b"x" * 3000 + b"\nline2\nline3\nline4\nmissing module: pytest\xff"
    failed = SimpleNamespace(returncode=1, stderr=stderr, stdout=b"private stdout")
    monkeypatch.setattr(aa.subprocess, "run", lambda *a, **kw: failed)
    with pytest.raises(ValueError, match="baseline") as caught:
        aa.functional()
    message = str(caught.value)
    assert len(message) < 1300
    assert "discard" not in message and "private stdout" not in message
    assert "line4\nmissing module: pytest" in message

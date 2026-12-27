"""Run the real A/A CLI on synthetic journals in a requirements-only environment."""

import json
import os
import subprocess
import sys
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(root):
    if find_spec("pytest") is not None:
        raise RuntimeError("Run this smoke check before installing pytest")
    os.environ["LEARNING_DB_PATH"] = str(root / "paper.db")
    for key in ("PAPER_METRICS_PATH", "PAPER_OBSERVATION_PATH", "PAPER_REVIEW_REGISTRY"):
        os.environ.pop(key, None)

    from learning.capture import paper_observer as observer
    from learning.paper_lab import aa
    from learning.store import LearningStore

    source = aa.trial.configuration()
    scope = f"{aa.EXCHANGE.exchange_id}:{source['strategy']}:{source['policy']}:15m"
    start = 10 * aa.DAY + aa.identity()["candle_close_grace_ms"]
    for recording, name in ((False, "off.db"), (True, "on.db")):
        key = "PAPER_OBSERVATION_PATH" if recording else "PAPER_METRICS_PATH"
        os.environ[key] = str(root / name)
        for i in range(193):
            heavy = i % 2 == 0
            stamp = start + i // 2 * aa.BUCKET + (0 if heavy else 400000)
            if recording:
                scan = f"{scope}:{stamp}"
                observer.emit("wave", scan, stamp + 1, dict(scope=scope, scan_id=scan, rows=[], losses={}))
            observer.emit("cycle", str(stamp), stamp, dict(
                aa=aa.identity(), aa_run=("a" if recording else "b") * 32,
                recording=recording, stamp=stamp, symbols=10, losses=dict(observer.losses),
                phases={"total": 340000 if heavy else 60000},
                ta_cache={"total": 10, "reused": 0 if heavy else 10},
            ))
            observer.flush()
        observer.finish_runs()
        del os.environ[key]

    with closing(LearningStore(str(root / "paper.db"))) as store, store._connect() as db:
        db.executemany("INSERT INTO wave_scan_intervals(exchange,strategy,policy,bucket_ms) VALUES (?,?,?,?)", [
            (aa.EXCHANGE.exchange_id, source["strategy"], source["policy"], 10 * aa.DAY + n * aa.BUCKET)
            for n in range(1, 96)
        ])
    output = root / "receipt.json"
    subprocess.run([
        sys.executable, "-m", "learning.paper_lab.aa",
        "--baseline", root / "off.db", "--observed", root / "on.db",
        "--paper", root / "paper.db", "--output", output,
    ], check=True, stdout=subprocess.DEVNULL)
    receipt = json.loads(output.read_text(encoding="utf-8"))
    aa.verify(receipt, receipt["report"]["created_ms"])
    print("Synthetic A/A CLI without pytest:", receipt["report"]["status"])


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        smoke(Path(directory))

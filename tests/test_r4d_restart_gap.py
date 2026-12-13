"""R4d: the process stops after the candle step wrote its evaluation and before sync.

Plan of 13/12/2026, Ca 1. Appendix A's first three candles; candle 3 stored a
mark of 103.5. The process exits right before ``sync(observe_at_ms=1700014400000)``;
a new process opens the same SQLite and handles candle 4. The control run (and a
failed peak write inside sync, R4c) keep the peak 101.071295 USDT, drawdown
1.8185%, new entries blocked at the 1% test limit.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEP3_MS = 1700014400000
PEAK = 101.071295

CHILD = """
import json, os, sys
from learning.paper_portfolio import PaperPortfolio
from tests.test_r4c_peak_restart import run_part

original = PaperPortfolio.sync
def stop(self, *args, **kwargs):
    if kwargs.get("observe_at_ms") == %d:
        os._exit(80)
    return original(self, *args, **kwargs)

if sys.argv[2] == "start":
    PaperPortfolio.sync = stop
    run_part(sys.argv[1], "start", False)
    sys.exit(0)
print(json.dumps(run_part(sys.argv[1], sys.argv[2], False)))
""" % STEP3_MS


def _run(db, part):
    return subprocess.run([sys.executable, "-c", CHILD, str(db), part], cwd=ROOT,
                          text=True, stdout=subprocess.PIPE)


def test_restart_between_candle_write_and_sync(tmp_path):
    db = tmp_path / "peak.db"
    assert _run(db, "start").returncode == 80, "the stop must hit the step-3 sync"
    resumed = _run(db, "resume")
    assert resumed.returncode == 0
    peaks, drawdown, allowed, reasons = json.loads(resumed.stdout.strip().splitlines()[-1])
    control = _run(tmp_path / "control.db", "all")
    c_peaks, c_drawdown, c_allowed, _ = json.loads(control.stdout.strip().splitlines()[-1])
    assert c_peaks[-1][0] == STEP3_MS and abs(c_peaks[-1][1] - PEAK) < 1e-6
    assert c_allowed is False and abs(c_drawdown - 1.8185) < 1e-3
    assert max(p[1] for p in peaks) == __import__("pytest").approx(PEAK, abs=1e-6)
    assert abs(drawdown - c_drawdown) < 1e-6
    assert allowed is False and reasons

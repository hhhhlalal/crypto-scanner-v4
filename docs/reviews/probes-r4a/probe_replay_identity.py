"""Probe: two-account replay with tight drawdown, MTM rise then fall, then a late entry.
Prints a canonical hash of the report (path-normalized) plus key fields."""
import sys, json, hashlib, tempfile, copy
from pathlib import Path
sys.path.insert(0, "."); sys.path.insert(0, "tests")
from tests.test_p9_portfolio_replay import setup, quote, contract
from learning.research.economic_portfolio import replay_portfolios

events = [setup('BTC/USDT', 0), quote(100, 1), quote(101.5, 2), quote(101.9, 3), quote(100.6, 4),
          setup('ETH/USDT', 5), quote(100, 6, 'ETH/USDT'), quote(100.4, 7), quote(102, 8, 'ETH/USDT')]
c = contract(events)
for dd in (50.0, 1.0, 0.5, 0.2):
    c2 = copy.deepcopy(c)
    c2['configs']['portfolio'].update(circuit_breakers_enabled=True, max_equity_drawdown_pct=dd,
                                      stress_loss_gate_enabled=False)
    with tempfile.TemporaryDirectory() as tmp:
        rep = replay_portfolios(copy.deepcopy(events), output_directory=Path(tmp) / 'r',
                                baseline={}, candidate={}, contract=c2)
        text = json.dumps(rep, sort_keys=True, default=str).replace(tmp, '<TMP>')
    b = rep['branches']['baseline']
    print(dd, hashlib.sha256(text.encode()).hexdigest()[:16], b['metrics'].get('funded_fills'),
          [ (r.get('symbol'), round(r.get('net_pnl_usdt') or 0, 6)) for r in b['ledger']])

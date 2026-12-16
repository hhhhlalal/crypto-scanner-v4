"""Run "python -m tests.a2_money_audit" on a candidate build. Nonzero means blocked.

All inputs are artificial, all SQLite files are temporary. No scanner process.
The expected amounts below use fixture quantities and elapsed time directly,
not the candidate's trade_outcomes, fee helpers or capital integrator.
"""
import json
import math
import tempfile
from pathlib import Path
from unittest.mock import patch

from learning.research import economic_portfolio as ep
from learning.research import opportunity_accounting as oa
from tests import test_p9_portfolio_replay as p
from tests import test_r2a_decision_time_ledger as r
from tests import test_r2b_partial_fee as f

H = 3_600_000
TOL = 1e-6


def check(name, actual, expected):
    ok = actual is not None and math.isclose(actual, expected, abs_tol=TOL, rel_tol=0)
    return dict(case=name, actual=actual, expected=expected, ok=ok)


def funding_feed(tail):
    # One settlement while long, another after exit proves coverage.
    events = [p.setup(), p.quote(100, 1000), p.quote(102, 4 * H)]
    if tail != "no_rates":
        for hour in (2, 10):
            events.append(dict(kind="funding", received_ms=p.STAMP + 10 * H,
                               funding_time_ms=p.STAMP + hour * H, exchange="binance",
                               symbol="BTC/USDT", funding_rate=.001, mark_price=101.))
        events.append(dict(kind="funding_coverage", exchange="binance", symbol="BTC/USDT",
                           source="fixture", start_ms=p.STAMP, end_ms=p.STAMP + 10 * H,
                           received_ms=p.STAMP + 10 * H))
    if tail == "quote":
        events.append(p.quote(102, 11 * H))
    if tail == "other_fill":
        events.extend([p.setup("ETH/USDT", 11 * H), p.quote(100, 11 * H + 1000, "ETH/USDT")])
    return events


def run_feed(path, tail, machine_hour=10):
    events = funding_feed(tail)
    locked = p.contract(events)
    locked["as_of_ms"] = p.STAMP + 12 * H
    # Replaying the identical file later must not change its settlement time.
    with patch("learning.storage.market_data._now_ms", return_value=p.STAMP + machine_hour * H):
        return p.replay(path, events, name=f"{tail}-{machine_hour}", locked=locked)


def check_feed(report, label):
    for name, branch in report["branches"].items():
        tag = f"R2a/{label}/{name}/"
        row, = [x for x in branch["ledger"] if x["symbol"].split("/")[0] == "BTC"]
        # The fixture has zero estimated funding. The post-exit rate is excluded.
        expected = row["net_pnl_usdt"] - row["quantity"] * 101 * .001
        yield check(tag + "net", branch["metrics"]["net_pnl_usdt"], expected)
        yield check(tag + "days", sum(b[name + "_pnl_usdt"] for b in report["paired_blocks"]), expected)
        yield check(tag + "comparison", report["branch_comparison"][name + "_closed_net_pnl_usdt"], expected)
        yield check(tag + "reconciled", branch["money_reconciliation"]["ok"], True)
        yield check(tag + "settled", row.get("settled_net_pnl_usdt"), expected)
        # ETH, when present, is still open. Only BTC has a final outcome.
        yield check(tag + "btc_adjusted", row.get("adjusted_after_close"), True)


def check_close(path):
    tracker, _, tid = r._closed(path)
    tracker.portfolio.sync(observe_at_ms=r.RECONCILED)
    with tracker.store._connect() as conn:
        rows = [dict(x) for x in conn.execute("SELECT * FROM paper_portfolio_positions")]
        account = tracker.portfolio.account_id
        money = oa.reconcile_branch(conn, account, rows)
        yield check("R2a/late/reconciled", money["ok"], True)
        yield check("R2a/late/closed", money["closed_net_pnl_usdt"], .087492618888889)
        yield check("R2a/late/settled", money.get("settled_net_pnl_usdt"), -.02370752)
        for field, amount in (("net_pnl_usdt", .097492618888889),
                              ("settled_net_pnl_usdt", -.01370752)):
            bad = [dict(rows[0], **{field: amount})]
            assert bad[0]["paper_trade_id"] == tid
            yield check("R2a/tamper/" + field, oa.reconcile_branch(conn, account, bad)["ok"], False)


def capital_cases(path, release=True):
    tracker, symbol, plan = f._book(path, config={"release_margin_on_partial": release})
    f._partial(tracker, symbol, plan)
    tracker.portfolio.sync(observe_at_ms=f.NOW + 5 * H)
    # Position opens one second into the interval. At +4 h half is sold.
    for state in ("open", "closed"):
        if state == "closed":
            f._close(tracker, symbol, plan)
            tracker.portfolio.sync(observe_at_ms=f.NOW + 20 * H)
        rows, _ = ep._ledger(tracker, {}, {}, {})
        for hour in ((0, 4, 5) if state == "open" else (5, 20, 25)):
            until = min(hour, 20)
            expected = 2.2 * max(0, until - 1 / 3600)
            if release:
                expected -= 1.1 * max(0, until - 4)
            actual = oa.capital_occupied_usdt_hours(rows, f.NOW + hour * H)
            yield check(f"R6/release={release}/{state}/{hour}h", actual, expected)


def audit(path):
    yield from check_close(path / "closed")
    for tail, hour in (("coverage", 10), ("quote", 10), ("other_fill", 10), ("other_fill", 40)):
        yield from check_feed(run_feed(path, tail, hour), f"{tail}/clock={hour}")
    for release in (False, True):
        yield from capital_cases(path / str(release), release)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        results = list(audit(Path(tmp)))
    failed = [row for row in results if not row["ok"]]
    print(json.dumps(dict(checks=len(results), failed=len(failed), mismatches=failed), indent=2))
    raise SystemExit(1 if failed else 0)

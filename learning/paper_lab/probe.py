"""G0's aggregate-only boundary. Never serialize a raw replay, even for debugging."""

from .books import STRESS, run_books
from .opportunities import Opportunities

BOOKS = ("A", "K2", "T1", "K3", "K9_0", "K9")


def evidence(report, source):
    """Only fixed names, booleans and counts cross the boundary."""
    scope = report["scope"]
    failures = set()
    for field in (
        "missing_recorded_intervals",
        "invalid_snapshots",
        "invalid_blocked",
        "mismatched_decisions",
        "unverified",
        "missing_class_snapshots",
        "missing_days",
        "missing_observation_days",
        "observation_losses",
    ):
        if scope.get(field):
            failures.add(field)
    if scope["verified"] and (
        scope["commits"] != [source["commit"]]
        or scope["settings"] != [source["settings"]]
    ):
        failures.add("different_source")
    continuity = scope.get("observation_continuity", {})
    if (
        not scope.get("wave_batches")
        or not continuity.get("runs")
        or continuity.get("issues")
    ):
        failures.add("incomplete_observations")
    ledger = scope["reconciliation"]
    if not ledger["ledger_ok"] or ledger["pending_funding"]:
        failures.add("ledger_or_funding")
    source_cash = report["source"]["source_ledger"]
    if source_cash["status"] != "ok" or source_cash.get("pending_funding"):
        failures.add("source_ledger")
    if not report["stress"]:
        parity = report["parity"]
        if (
            not parity["identical_A"]
            or parity["discrepancies"]
            or parity["cash"]["status"] == "different"
        ):
            failures.add("baseline_mismatch")
    for name in BOOKS:
        book = report["books"][name]
        if book["status"] == "no_pairs" and not book["setups"]:
            continue
        if (
            book["status"] != "shadow"
            or book.get("unknown")
            or not book.get("reconciled")
            or not book.get("cash_reconciled")
            or book.get("max_entry_risk_pct", 0) > 1.0000001
        ):
            failures.add("book_integrity")
        for code in (
            "unverified_funding",
            "blocked_equity",
            "missing_contract_size",
            "missing_marks",
        ):
            if book.get("counts", {}).get(code):
                failures.add(code)
        for code in (
            "missing_blocker",
            "missing_path",
            "late_bars",
            "late_exit_bars",
            "invalid_snapshot",
            "unverified_expiry",
        ):
            if book.get("changes", {}).get("counts", {}).get(code):
                failures.add(code)
    return {
        "issues": sorted(failures),
        "registration": {
            k: int(scope[k])
            for k in (
                "in_scope_total",
                "eligible",
                "immature",
                "verified",
                "unverified",
                "mature_missing_label",
                "late_bars",
                "unknown_class",
                "blocked_attempts",
                "wave_batches",
            )
        },
    }


def probe(store, journal, source, start, end, exchange):
    if (
        journal.scope != f"{exchange}:{source['strategy']}:{source['policy']}:15m"
        or journal.window != (start, end)
    ):
        raise ValueError("Observation scope mismatch")
    output = {}
    cohort = None
    for label, stress in (("base", False), ("stress", True)):
        pairs = Opportunities()
        raw = run_books(
            store,
            journal,
            source["strategy"],
            source["policy"],
            start,
            end,
            stress=stress,
            exchange=exchange,
            opportunities=pairs,
        )
        if set(pairs.books) != set(BOOKS):
            raise ValueError("Incomplete replay")
        if cohort is not None and cohort != pairs.rows:
            raise ValueError("Base and stress have different opportunities")
        cohort = pairs.rows
        quality = evidence(raw, source)
        quality["issues"] = sorted(set(quality["issues"]) | journal.cycle_issues)
        output[label] = {**quality, "pairs": pairs.report()}
        del raw
    return {
        "scenarios": output,
        "stress_parameters": dict(STRESS),
        "auto_promote": False,
    }

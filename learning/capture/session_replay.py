"""Continuous, offline Phase B replay. Commit a checkpoint only after closing and auditing its ledger."""
from __future__ import annotations

import copy
import hashlib
import uuid
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from learning.research import economic_portfolio as engine
from learning.research.capital_efficiency import DEFAULT_LEVELS_USDT, _partial_releases, _restart
from learning.capture.market_session import SessionEvents, read_json, write_json
from learning.research.cohort import digest, engine_fingerprint

VERSION = "phase-b-replay-v1"
SCENARIOS = (0, 6, 12)
BRANCHES = ("baseline", "candidate")


def _db_hash(path):
    # Only a closed SQLite database with no uncheckpointed pages may be published.
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Damaged session ledger")
    wal = Path(str(path) + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("Uncheckpointed ledger")
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def _verify(directory, identity):
    record = read_json(directory / "checkpoint.json")
    signature = record.pop("checkpoint_hash")
    if signature != digest(record) or record["identity"] != identity:
        raise ValueError("Wrong session checkpoint")
    branch = record["result"]
    db = directory / "ledger.db"
    if _db_hash(db) != record["database_hash"] or digest(branch["ledger"]) != branch["ledger_hash"]:
        raise ValueError("Session ledger integrity mismatch")
    money = branch["money_reconciliation"]
    account = money["account"]
    restart = _restart(db, identity["account"], branch["ledger"], account["account_balance_usdt"],
                       identity["capital_usdt"])
    funded = [r for r in branch["ledger"] if r["allocation_status"] in ("OPEN", "CLOSED")]
    releases = _partial_releases(funded)
    curve = branch["curve_summary"]
    if (not money["ok"] or not releases["ok"] or not restart.get("ok")
            or curve["points"] != identity["events"]
            or abs(curve["final"]["realized_balance_usdt"] - restart["reopened_balance_usdt"]) > 1e-6
            or not branch["opportunity_accounting"]["every_opportunity_has_one_state"]):
        raise ValueError("Session money or opportunity reconciliation failed")
    funding = branch["funding_diagnostics"]
    summary = {key: funding.get(key, []) for key in
               ("settled_trade_ids", "unverified_trade_ids", "conflicted_trade_ids")}
    return dict(identity=identity, funding=summary, result_hash=digest(branch), ledger_hash=branch["ledger_hash"],
                metrics=branch["metrics"], curve=curve, restart=restart, partial_exit=releases,
                rejections=branch["rejections"], opportunities=branch["opportunity_accounting"]["counts"],
                blocking_reasons=branch["coverage"]["blocking_reasons"])


def _run_one(events, output, directory, identity, configs, missing, contract):
    # Work directories left by a killed process are evidence, never a source of state.
    # Rebuild the unfinished ledger from event zero without touching any committed one.
    stage = Path(tempfile.mkdtemp(prefix="unfinished-", dir=output))
    result = engine._run(events, stage, configs, {}, missing, contract, identity["extra_bps"],
                         identity["latency_ms"], identity["depth_multiplier"], compact=True)
    record = dict(identity=identity, result=result, database_hash=_db_hash(stage / "ledger.db"))
    write_json(stage / "checkpoint.json", dict(record, checkpoint_hash=digest(record)))
    verified = _verify(stage, identity)
    if directory.exists():
        raise FileExistsError(directory)
    stage.rename(directory)
    return verified


def _source(events):
    contract = events.manifest["contract"]
    if contract["source"] == "observed_feed":
        from ops.capture_quality import audit_capture
        quality = audit_capture(events.path)
        if (quality["status"] != "replay_input_only" or quality["blocking_reasons"]
                or quality["cohort_hash"] != events.manifest["cohort_hash"]
                or set(quality["coverage"]) != {"BTC/USDT", "ETH/USDT"}):
            raise ValueError("Session quality failed")
    elif contract["source"] == "synthetic_fixture":
        quality = {"status": "synthetic_fixture"}
    else:
        raise ValueError("Unsupported session source")
    missing = engine._validate(events, contract, ({}, {}))
    if missing.get("feed.explicit_gap") or contract.get("capture_issues"):
        raise ValueError("Interrupted session")
    engine._input_hashes(events, contract, {}, {}, events.manifest)
    return quality, missing


def replay_session(directory, output_directory, *, resume=False):
    """Reconcile all 24 independent ledgers over exactly one sealed stream."""
    events = SessionEvents(directory)
    quality, missing = _source(events)
    source = events.manifest
    output = Path(output_directory).resolve()
    if output == events.path.resolve() or events.path.resolve() in output.parents:
        raise ValueError("Use a separate output directory")
    plan = dict(version=VERSION, source_hash=source["cohort_hash"], dataset_hash=source["dataset_hash"],
                engine_hash=source["engine_hash"], levels=list(DEFAULT_LEVELS_USDT),
                branches=list(BRANCHES), stress_bps=list(SCENARIOS), policies_identical=True,
                only_changed="portfolio.initial_balance_usdt")
    if resume:
        if read_json(output / "plan.json") != plan:
            raise ValueError("Resume requires the same session and engine")
    else:
        output.mkdir(parents=True, exist_ok=False)
        write_json(output / "plan.json", plan)
    final = output / "report.json"
    results = []
    reasons = {"identical_branch_policies", "research_replay_only"}
    if source["contract"]["source"] == "observed_feed":
        reasons.add("funding_settlement_not_verified")
    ordered = [f"capital-{capital:g}-{extra}-{name}" for capital in DEFAULT_LEVELS_USDT
               for extra in SCENARIOS for name in BRANCHES]
    present = {d.name for d in output.glob("capital-*")}
    if (present != set(ordered[:len(present)]) or (final.exists() and len(present) != len(ordered))):
        raise ValueError("Missing or unexpected session checkpoint")
    started_new = False
    for capital in DEFAULT_LEVELS_USDT:
        contract = copy.deepcopy(source["contract"])
        contract["configs"]["portfolio"]["initial_balance_usdt"] = capital
        # A derived manifest references its parent. Never reuse the original seal after changing capital.
        derived = dict(source, contract=contract, contract_hash=digest(contract),
                       parent_cohort_hash=source["cohort_hash"])
        derived.pop("cohort_hash")
        derived["cohort_hash"] = digest(derived)
        engine._input_hashes(events, contract, {}, {}, derived)
        configs = engine._configurations(contract)
        latency, depth = engine._stress_parameters(contract)
        for extra in SCENARIOS:
            for name in BRANCHES:
                folder = output / f"capital-{capital:g}-{extra}-{name}"
                identity = dict(capital_usdt=capital, branch=name, extra_bps=extra,
                                latency_ms=latency if extra else 0, depth_multiplier=depth if extra else 1,
                                account=configs["portfolio"].account_id, events=len(events),
                                source_hash=source["cohort_hash"], derived_hash=derived["cohort_hash"],
                                contract_hash=derived["contract_hash"], plan_hash=digest(plan))
                if folder.exists():
                    if not resume or started_new or folder.is_symlink():
                        raise ValueError("Unexpected or out-of-order checkpoint")
                    item = _verify(folder, identity)
                else:
                    if final.exists():
                        raise ValueError("Missing committed session ledger")
                    started_new = True
                    item = _run_one(events, output, folder, identity, configs, missing, contract)
                results.append(item)
                reasons.update(item["blocking_reasons"])
                if name == "candidate" and item["result_hash"] != results[-2]["result_hash"]:
                    raise ValueError("Identical policies diverged")
    if (engine_fingerprint() != plan["engine_hash"] or SessionEvents(directory).manifest != source
            or _source(events)[0] != quality):
        raise ValueError("Session changed during replay")
    report = dict(plan=plan, quality=quality, ledgers=results, reconciled=True,
                  eligible_for_economic_evidence=False, blocking_reasons=sorted(reasons),
                  paper_only=True, auto_promote=False)
    report["report_hash"] = digest(report)
    if final.exists():
        if read_json(final) != report:
            raise ValueError("Published report changed")
    else:
        pending = output / f"pending-{uuid.uuid4().hex}.json"
        write_json(pending, report)
        pending.rename(final)
    return report

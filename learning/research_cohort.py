"""Read-only coverage audits and immutable, arrival-ordered research cohorts."""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

FORMAT = "portfolio-cohort-v1"


def encode(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def engine_fingerprint() -> str:
    root = Path(__file__).resolve().parents[1]
    names = ("learning/risk_engine.py", "learning/_portfolio_sizing.py",
             "learning/_portfolio_execution.py", "learning/_portfolio_risk_gates.py",
             "learning/_portfolio_equity.py", "learning/_live_matching.py",
             "learning/_portfolio_reporting.py", "learning/_tracker_helpers.py",
             "learning/backtest.py", "learning/execution_quotes.py",
             "learning/_setup_registration.py", "learning/execution_simulator.py",
             "learning/scalp_replay.py", "learning/economic_portfolio.py",
             "learning/scalp_observation.py", "learning/signal_clock.py", "ops/research_capture.py",
             "learning/replay_policy.py", "learning/partial_exit.py", "learning/regime.py",
             "learning/candle_context.py",
             "learning/economic_evidence.py", "learning/market_router.py",
             "learning/experiment_matrix.py", "learning/research_cohort.py",
             "learning/market_producers.py", "config/router.py", "config/execution.py",
             "config/base.py", "scanner/scalp_engine.py")
    contents = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                for name in names if (root / name).is_file()}
    from config import SCALP
    return digest({"files": contents, "scalp": asdict(SCALP)})


def audit_database(database: str | Path, *, as_of_ms: int | None = None) -> dict:
    """Inventory a database snapshot; as_of_ms labels it without filtering rows."""
    path = Path(database).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
        def rows(sql: str) -> list[dict]:
            return [dict(row) for row in conn.execute(sql)]
        cohorts = rows("""SELECT strategy_type,strategy_version,policy_version,execution_model,
            exchange,symbol,side,timeframe,tracking_horizon_bars,COUNT(*) AS setups,
            SUM(fill_time_ms IS NOT NULL) AS virtual_fills,
            SUM(exit_time_ms IS NOT NULL AND net_r IS NOT NULL) AS mature_outcomes,
            SUM(exit_time_ms IS NULL) AS pending_outcomes,
            SUM(status='DATA_REPAIR_PENDING') AS quarantine,
            SUM(dca_count>0) AS legacy_dca,
            SUM(exchange_rules_json IS NULL OR exchange_rules_json='{}') AS missing_rules,
            SUM(max_leverage_at_signal IS NULL) AS missing_leverage,
            SUM(order_book_observed_at_ms IS NULL) AS missing_book_time,
            SUM(funding_interval_hours IS NULL) AS missing_funding_context,
            MIN(created_at_ms) AS first_ms,MAX(updated_at_ms) AS last_ms
            FROM paper_trades GROUP BY strategy_type,strategy_version,policy_version,
            execution_model,exchange,symbol,side,timeframe,tracking_horizon_bars""") if "paper_trades" in tables else []
        duplicates = rows("""SELECT exchange,symbol,side,signal_time_ms,strategy_version,
            policy_version,COUNT(*) AS copies FROM paper_trades
            GROUP BY exchange,symbol,side,signal_time_ms,strategy_version,policy_version
            HAVING COUNT(*)>1""") if "paper_trades" in tables else []
        funded = rows("""SELECT allocation_status,COUNT(*) AS positions,
            SUM(closed_at_ms IS NOT NULL) AS closed,
            SUM(net_pnl_usdt) AS net_pnl_usdt,SUM(cost_usdt) AS cost_usdt,
            SUM(json_valid(execution_json) AND
                json_extract(execution_json,'$.sizing_version')='single-entry-risk-v2') AS p8_positions
            FROM paper_portfolio_positions GROUP BY allocation_status""") if "paper_portfolio_positions" in tables else []
        reconciliations = rows("""SELECT a.account_id,a.initial_balance_usdt,a.realized_balance_usdt,
            a.realized_balance_usdt-a.initial_balance_usdt-
                COALESCE(SUM(CASE WHEN e.event_type IN ('POSITION_SETTLED','POSITION_VOIDED')
                    THEN e.amount_usdt ELSE 0 END),0)
                AS unexplained_balance_delta_usdt
            FROM paper_accounts a LEFT JOIN paper_portfolio_events e USING(account_id)
            GROUP BY a.account_id""") if "paper_accounts" in tables else []
        trials = {}
        for namespace in ("forward", "incumbent"):
            table = namespace + "_trial_state"
            if table in tables:
                trials[namespace] = rows(f"SELECT trial_id,state,reason FROM {table}")
        if "scalp_research_experiments" in tables:
            trials["scalp"] = rows("""SELECT scope,epoch,created_at_ms,
                json_extract(state_json,'$.engine') AS engine,
                json_extract(state_json,'$.forward') AS forward_window
                FROM scalp_research_experiments""")
        from learning.fill_quality import summary as fill_quality_summary
        fill_quality = fill_quality_summary(conn)
        foreign_keys = [list(row) for row in conn.execute("PRAGMA foreign_key_check")]
    blockers = []
    if integrity != "ok" or foreign_keys:
        blockers.append("database_integrity")
    if duplicates:
        blockers.append("duplicate_opportunities")
    if any(abs(row["unexplained_balance_delta_usdt"]) > 1e-7 for row in reconciliations):
        blockers.append("ledger_reconciliation")
    if fill_quality["confidence"] == "blocked":
        blockers.append("approximate_execution_data")
    scalp = [row for row in cohorts if row["strategy_type"] == "SCALP" and not row["legacy_dca"]]
    if not scalp or not any(row["mature_outcomes"] for row in scalp):
        blockers.append("no_mature_single_entry_scalp_cohort")
    report = {"format": FORMAT, "generated_at_ms": int(time.time()*1000),
              "as_of_ms": as_of_ms, "database_name": path.name, "read_only": True,
              "integrity": integrity, "foreign_key_errors": foreign_keys,
              "cohorts": cohorts, "funded_positions": funded, "duplicate_opportunities": duplicates,
              "accounts": reconciliations, "trials": trials, "fill_quality": fill_quality, "blocking_reasons": blockers,
              "quote_feed_capture": "requires_separate_arrival_ordered_feed",
              "economic_evidence_passed": False}
    return {**report, "manifest_hash": digest(report)}


def freeze_cohort(events: list[dict], contract: dict, directory: str | Path) -> dict:
    """Lock inputs before evaluation; never replace an existing cohort directory."""
    contract = json.loads(encode(contract))
    if contract.get("source") not in {"observed_feed", "synthetic_fixture", "prospective_capture"}:
        raise ValueError("Explicit cohort provenance is required")
    as_of = contract.get("as_of_ms")
    if isinstance(as_of, bool) or not isinstance(as_of, int) or as_of <= 0:
        raise ValueError("A positive integer data cutoff is required")
    received = [event.get("received_ms") for event in events]
    if any(isinstance(stamp, bool) or not isinstance(stamp, int) or not 0 <= stamp <= as_of for stamp in received):
        raise ValueError("Every arrival must be an integer at or before the data cutoff")
    if received != sorted(received):
        raise ValueError("Arrival order must not be sorted or rewritten")
    if not contract.get("scope") or not contract.get("configs"):
        raise ValueError("Lock scope and common account/cost/execution configurations")
    path = Path(directory).resolve()
    path.mkdir(parents=True, exist_ok=False)
    event_bytes = "".join(encode(event) + "\n" for event in events).encode()
    manifest = {"format": FORMAT, "registered_at_ms": int(time.time()*1000),
                "events": len(events), "contract": contract, "contract_hash": digest(contract),
                "engine_hash": engine_fingerprint(),
                "dataset_hash": hashlib.sha256(event_bytes).hexdigest()}
    manifest["cohort_hash"] = digest(manifest)
    (path / "events.jsonl").write_bytes(event_bytes)
    (path / "manifest.json").write_text(encode(manifest), encoding="utf-8")
    return manifest


def load_cohort(directory: str | Path, *, require_current_engine: bool = True) -> tuple[dict, list[dict]]:
    path = Path(directory).resolve(strict=True)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    raw = (path / "events.jsonl").read_bytes()
    unsigned = {key: value for key, value in manifest.items() if key != "cohort_hash"}
    if (manifest.get("format") != FORMAT or manifest.get("cohort_hash") != digest(unsigned)
            or manifest.get("dataset_hash") != hashlib.sha256(raw).hexdigest()
            or manifest.get("contract_hash") != digest(manifest.get("contract"))):
        raise ValueError("Cohort integrity check failed")
    if require_current_engine and manifest["engine_hash"] != engine_fingerprint():
        raise ValueError("Engine changed after cohort registration")
    events = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(events) != manifest["events"]:
        raise ValueError("Cohort event count mismatch")
    return manifest, events

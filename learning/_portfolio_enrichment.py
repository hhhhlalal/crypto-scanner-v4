"""Board and event decoration with portfolio positions, margin, and unrealized PnL."""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List

from learning._portfolio_helpers import _round, _number
from learning._portfolio_reporting import snapshot


def enrich_events(
    portfolio: Any, events: Iterable[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Thêm sizing/PnL tài khoản vào transition gửi terminal/ntfy."""
    records = [dict(event) for event in events]
    ids = [str(event.get("paper_trade_id") or "") for event in records]
    ids = [trade_id for trade_id in ids if trade_id]
    if not ids:
        return records
    placeholders = ",".join("?" for _ in ids)
    with portfolio.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM paper_portfolio_positions
            WHERE account_id=? AND paper_trade_id IN ({placeholders})
            """,
            (portfolio.account_id, *ids),
        ).fetchall()
    by_id = {str(row["paper_trade_id"]): row for row in rows}
    for event in records:
        row = by_id.get(str(event.get("paper_trade_id") or ""))
        if row is None:
            continue
        event.update(
            {
                "account_allocation_status": str(row["allocation_status"]),
                "account_risk_gate_status": row["risk_gate_status"],
                "account_portfolio_risk_status": row[
                    "portfolio_risk_status"
                ],
                "account_correlation_cluster_size": row[
                    "correlation_cluster_size"
                ],
                "account_margin_usdt": _round(_number(row["margin_usdt"])),
                "account_notional_usdt": _round(_number(row["notional_usdt"])),
                "account_max_leverage": _round(_number(row["max_leverage"]), 2),
                "account_risk_usdt": _round(_number(row["actual_risk_usdt"])),
                "account_net_pnl_usdt": _round(_number(row["net_pnl_usdt"])),
                "account_balance_after_usdt": _round(
                    _number(row["balance_after_usdt"])
                ),
            }
        )
        try:
            event["account_correlation_gate"] = json.loads(
                row["correlation_cluster_json"] or "{}"
            )
        except (TypeError, json.JSONDecodeError):
            event["account_correlation_gate"] = {}
        try:
            event["account_portfolio_risk_gate"] = json.loads(
                row["portfolio_risk_json"] or "{}"
            )
        except (TypeError, json.JSONDecodeError):
            event["account_portfolio_risk_gate"] = {}
    return records


def enrich_board(
    portfolio: Any, board: Dict[str, Any], display_quotes=None
) -> Dict[str, Any]:
    """Gắn PnL USDT/position size vào board mà không đổi lifecycle."""
    output = dict(board or {})
    snap = snapshot(portfolio, display_quotes=display_quotes, now_ms=output.get("generated_at_ms"))
    lookup = dict(snap.pop("positions_by_trade_id", {}) or {})
    snap.pop("positions", None)
    output["portfolio"] = snap
    output["recent_events"] = enrich_events(
        portfolio, list(output.get("recent_events") or [])
    )
    trade_ids = [
        str(item.get("paper_trade_id") or "")
        for section in ("long_positions", "short_positions")
        for item in list(output.get(section) or [])
    ]
    trade_ids = [trade_id for trade_id in trade_ids if trade_id]
    allocation_rows: Dict[str, Any] = {}
    if trade_ids:
        placeholders = ",".join("?" for _ in trade_ids)
        with portfolio.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT paper_trade_id, allocation_status, risk_gate_status,
                       correlation_cluster_size, correlation_cluster_json,
                       portfolio_risk_status, portfolio_risk_json,
                       execution_status, execution_reason,
                       execution_fill_fraction, execution_json,
                       circuit_breaker_status, circuit_breaker_json
                FROM paper_portfolio_positions
                WHERE account_id=? AND paper_trade_id IN ({placeholders})
                """,
                (portfolio.account_id, *trade_ids),
            ).fetchall()
        allocation_rows = {str(row["paper_trade_id"]): row for row in rows}

    for section in ("long_positions", "short_positions"):
        enriched = []
        for raw in list(output.get(section) or []):
            item = dict(raw)
            trade_id = str(item.get("paper_trade_id") or "")
            allocation = lookup.get(trade_id)
            allocation_row = allocation_rows.get(trade_id)
            raw_status = (
                str(allocation_row["allocation_status"])
                if allocation_row is not None
                else "NOT_SYNCED"
            )
            item.update(
                {
                    "entry_fill_confirmed": True,
                    "position_state_label": "PAPER ĐÃ KHỚP · ĐANG CHẠY",
                    "account_allocation_status": raw_status,
                    "account_funded": raw_status == "OPEN",
                    "account_allocation_label": {
                        "OPEN": "ĐÃ CẤP VỐN",
                        "BLOCKED_CORRELATION": "CHỈ THEO DÕI · CHẶN TƯƠNG QUAN",
                        "BLOCKED_PORTFOLIO_RISK": "CHỈ THEO DÕI · HẾT NGÂN SÁCH RỦI RO",
                        "BLOCKED_CIRCUIT_BREAKER": "CHỈ THEO DÕI · CIRCUIT BREAKER",
                        "BLOCKED_SYMBOL_COOLDOWN": "CHỈ THEO DÕI · COIN ĐANG NGHỈ SAU SL",
                        "REJECTED_EXCHANGE_RULES": "CHỈ THEO DÕI · KHÔNG ĐẠT RULE SÀN",
                        "REJECTED_NO_FREE_MARGIN": "CHỈ THEO DÕI · HẾT MARGIN",
                        "REJECTED_INVALID_GEOMETRY": "CHỈ THEO DÕI · PLAN KHÔNG HỢP LỆ",
                        "NOT_SYNCED": "ĐANG ĐỒNG BỘ",
                    }.get(raw_status, f"CHỈ THEO DÕI · {raw_status}"),
                }
            )
            if allocation_row is not None:
                item["account_risk_gate_status"] = allocation_row[
                    "risk_gate_status"
                ]
                item["account_correlation_cluster_size"] = allocation_row[
                    "correlation_cluster_size"
                ]
                item["account_portfolio_risk_status"] = allocation_row[
                    "portfolio_risk_status"
                ]
                item["account_execution_status"] = allocation_row[
                    "execution_status"
                ]
                item["account_execution_reason"] = allocation_row[
                    "execution_reason"
                ]
                item["account_execution_fill_fraction"] = allocation_row[
                    "execution_fill_fraction"
                ]
                item["account_circuit_breaker_status"] = allocation_row[
                    "circuit_breaker_status"
                ]
                try:
                    item["account_correlation_gate"] = json.loads(
                        allocation_row["correlation_cluster_json"] or "{}"
                    )
                except (TypeError, json.JSONDecodeError):
                    item["account_correlation_gate"] = {}
                try:
                    item["account_portfolio_risk_gate"] = json.loads(
                        allocation_row["portfolio_risk_json"] or "{}"
                    )
                except (TypeError, json.JSONDecodeError):
                    item["account_portfolio_risk_gate"] = {}
                try:
                    item["account_execution"] = json.loads(
                        allocation_row["execution_json"] or "{}"
                    )
                except (TypeError, json.JSONDecodeError):
                    item["account_execution"] = {}
                try:
                    item["account_circuit_breaker"] = json.loads(
                        allocation_row["circuit_breaker_json"] or "{}"
                    )
                except (TypeError, json.JSONDecodeError):
                    item["account_circuit_breaker"] = {}
            if allocation:
                item.update(
                    {
                        "account_margin_usdt": allocation["margin_usdt"],
                        "account_notional_usdt": allocation["notional_usdt"],
                        "account_quantity": allocation["quantity"],
                        "account_max_leverage": allocation["max_leverage"],
                        "account_leverage_source": allocation["leverage_source"],
                        "account_risk_usdt": allocation["actual_risk_usdt"],
                        "account_unrealized_pnl_usdt": allocation[
                            "unrealized_pnl_usdt"
                        ],
                        "account_net_r_live": allocation["net_r_live"],
                    }
                )
            enriched.append(item)
        output[section] = enriched
    output["positions"] = sorted(
        [
            *list(output.get("long_positions") or []),
            *list(output.get("short_positions") or []),
        ],
        key=lambda item: (
            float(item.get("distance_to_stop_pct") or 0.0),
            float(item.get("pnl_pct") or 0.0),
        ),
    )
    output["portfolio_allocated_open"] = sum(
        bool(item.get("account_funded")) for item in output["positions"]
    )
    output["portfolio_observation_only_open"] = sum(
        not bool(item.get("account_funded")) for item in output["positions"]
    )
    return output

"""Exchange metadata helpers for market max leverage and order execution filters."""

from __future__ import annotations

import math
from typing import Any, Dict, Optional
from data_collector.models import _optional_float


def market_max_leverage(exchange: Any, symbol: str) -> Optional[float]:
    """Đọc max leverage từ metadata đã load, không phát sinh request mới."""
    try:
        market = exchange.market(symbol) or {}
    except Exception:
        market = (getattr(exchange, "markets", {}) or {}).get(symbol, {})
    info = market.get("info") or {}
    leverage_limits = (market.get("limits") or {}).get("leverage") or {}
    candidates = (
        leverage_limits.get("max"),
        market.get("maxLeverage"),
        info.get("maxLeverage"),
        info.get("max_leverage"),
        info.get("leverage"),
    )
    for value in candidates:
        parsed = _optional_float(value)
        if parsed is not None and parsed >= 1:
            return parsed

    # Một số futures exchange chỉ trả initial margin %. Suy ra leverage
    # tối đa của bracket nhỏ nhất = 100 / initial-margin-percent.
    margin_pct = _optional_float(
        info.get("requiredMarginPercent") or info.get("initialMarginPercent")
    )
    if margin_pct is not None and margin_pct > 0:
        return 100.0 / margin_pct
    return None


def market_lifecycle(exchange: Any, symbol: str) -> Dict[str, Any]:
    """Listing/delisting time from loaded metadata (funding-schedule-v1); {} if unknown."""
    from learning.sources.funding_schedule import lifecycle_from_market

    try:
        market = exchange.market(symbol) or {}
    except Exception:
        market = (getattr(exchange, "markets", {}) or {}).get(symbol, {})
    life = lifecycle_from_market(market)
    if life["listed_at_ms"] is None and life["delisted_at_ms"] is None:
        return {}
    return life


def market_execution_rules(exchange: Any, symbol: str) -> Dict[str, Any]:
    """Chuẩn hóa PRICE/LOT/NOTIONAL filters từ metadata đã load.

    Ưu tiên raw Binance filters vì ``precision`` của CCXT có thể mang
    semantics khác nhau theo precisionMode. Unified limits chỉ làm
    fallback cho sàn khác hoặc metadata thiếu filter.
    """
    try:
        market = exchange.market(symbol) or {}
    except Exception:
        market = (getattr(exchange, "markets", {}) or {}).get(symbol, {})
    info = market.get("info") or {}
    filters = {
        str(item.get("filterType") or "").upper(): item
        for item in (info.get("filters") or [])
        if isinstance(item, dict)
    }
    lot = filters.get("MARKET_LOT_SIZE") or filters.get("LOT_SIZE") or {}
    price_filter = filters.get("PRICE_FILTER") or {}
    notional_filter = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
    limits = market.get("limits") or {}
    amount_limits = limits.get("amount") or {}
    cost_limits = limits.get("cost") or {}

    def first_positive(*values: Any) -> Optional[float]:
        for value in values:
            if isinstance(value, bool):
                continue
            parsed = _optional_float(value)
            if parsed is not None and math.isfinite(parsed) and parsed > 0:
                return parsed
        return None

    contract_size = first_positive(market.get("contractSize"))
    return {
        "price_tick": first_positive(price_filter.get("tickSize")),
        "quantity_step": first_positive(lot.get("stepSize")),
        "min_quantity": first_positive(
            lot.get("minQty"), amount_limits.get("min")
        ),
        "max_quantity": first_positive(
            lot.get("maxQty"), amount_limits.get("max")
        ),
        "min_notional": first_positive(
            notional_filter.get("minNotional"),
            notional_filter.get("notional"),
            cost_limits.get("min"),
        ),
        "max_notional": first_positive(
            notional_filter.get("maxNotional"), cost_limits.get("max")
        ),
        "contract_size": contract_size,
        "source": "exchange_metadata",
        **market_identity(market),
    }


def market_identity(market: Dict[str, Any]) -> Dict[str, Any]:
    """contract-identity-v1: what the exchange's own market states about the contract.

    Only fields the market carries are copied (symbol, type, linear, inverse,
    settle); nothing is inferred here. The capital gate and ``rule_at`` compare
    them with the trade's contract through ``learning.contract_identity``.
    """
    found: Dict[str, Any] = {}
    symbol = market.get("symbol")
    if isinstance(symbol, str) and symbol.strip():
        found["symbol"] = symbol.strip()
    kind = market.get("type")
    if isinstance(kind, str) and kind.strip():
        found["market_type"] = kind.strip().lower()
    # Keep independent statements so a contradictory or missing type cannot
    # turn spot metadata into a legacy USDT perpetual.
    if "market_type" in market:
        found["market_type"] = market["market_type"]
        if "type" in market:
            found["type"] = market["type"]
    for key in ("spot", "contract", "swap", "future", "linear", "inverse"):
        if market.get(key) is not None:
            found[key] = market[key]
    settle = market.get("settle")
    if isinstance(settle, str) and settle.strip():
        found["settle"] = settle.strip().upper()
    return found

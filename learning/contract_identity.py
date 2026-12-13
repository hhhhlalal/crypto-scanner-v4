"""contract-identity-v1: one contract identity for collector, capture, replay and capital.

The scanner trades Binance USD-M contracts. Its own names for one such contract
differ by path: the collector sees ``binanceusdm`` or ``binance`` and
``BTC/USDT:USDT``, research rows strip it to ``binance`` and ``BTC/USDT``. This
module decides when two names are the same contract and keeps every other pair
apart: spot, inverse (COIN-M), delivery and another venue never match a USD-M
perpetual. It never fills in a missing name; an unidentifiable input returns
``None`` and the caller refuses it.

The raw exchange and symbol stay in the returned identity for tracing.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

VERSION = "contract-identity-v1"
BINANCE = frozenset({"binance", "binanceusdm", "binancecoinm"})
_SYMBOL = re.compile(r"([A-Z0-9]+)/([A-Z0-9]+)(?::([A-Z0-9]+)(?:-([0-9]+))?)?")
# Legacy names: in this scanner a Binance ``X/USDT`` with no settle means the
# USD-M perpetual (``live_prices.contract_id``). Nothing else gets a default.
_LEGACY_SETTLE = frozenset({"USDT"})
_KINDS = frozenset({"spot", "linear_perpetual", "linear_delivery",
                    "inverse_perpetual", "inverse_delivery"})


def _text(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def declared(market: Optional[Mapping[str, Any]]) -> Optional[dict]:
    """What a market or rule states about its own contract kind.

    Reads ccxt market fields (``type``, ``spot``, ``linear``, ``inverse``) or the
    ``market_type`` a stamped rule carries. Returns ``{"spot", "side", "term"}``
    with None where nothing is stated, or None when the statement contradicts
    itself (such a source identifies nothing).
    """
    found = dict(spot=None, side=None, term=None)
    if not market:
        return found
    statements = []
    for field in ("market_type", "type"):
        if market.get(field) is None:
            continue
        kind = (_text(market[field]) or "").lower()
        if kind == "spot":
            statements.append(("spot", True))
        elif kind in _KINDS:
            side, term = kind.split("_")
            statements.extend([("side", side), ("term", term)])
        elif kind == "swap":
            statements.append(("term", "perpetual"))
        elif kind in ("future", "delivery"):
            statements.append(("term", "delivery"))
        else:
            return None
    for flag in ("spot", "contract", "linear", "inverse", "swap", "future"):
        if market.get(flag) is not None and not isinstance(market[flag], bool):
            return None
    if market.get("spot") is not None:
        statements.append(("spot", market["spot"]))
    if market.get("contract") is not None:
        statements.append(("spot", not market["contract"]))
    for flag, key, value in (("linear", "side", "linear"), ("inverse", "side", "inverse"),
                             ("swap", "term", "perpetual"), ("future", "term", "delivery")):
        if market.get(flag):
            statements.append((key, value))
    for key, value in statements:
        if value is None:
            continue
        if found[key] not in (None, value):
            return None
        found[key] = value
    if (found["side"] or found["term"]) and found["spot"] is None:
        found["spot"] = False
    if found["spot"] is True and (found["side"] or found["term"]):
        return None
    return found


def _agrees(kind: str, stated: dict) -> bool:
    if stated["spot"] is not None and stated["spot"] != (kind == "spot"):
        return False
    if kind == "spot":
        return True
    side, term = kind.split("_")
    return stated["side"] in (None, side) and stated["term"] in (None, term)


def contract_identity(exchange: Any, symbol: Any,
                      market: Optional[Mapping[str, Any]] = None) -> Optional[dict]:
    """Canonical identity of one contract, or None when it cannot be identified.

    ``market`` holds what the source states about the contract (a ccxt market
    or a stamped rule): its type and settle asset must agree with the symbol.
    """
    raw_exchange, raw_symbol = _text(exchange), _text(symbol)
    if raw_exchange is None or raw_symbol is None:
        return None
    venue = raw_exchange.lower()
    stated = declared(market)
    if stated is None:
        return None
    stated_settle = _text((market or {}).get("settle"))
    if venue not in BINANCE:
        # Other venues keep their own names: no alias is assumed for them.
        kind = None
        if stated["spot"] is True:
            kind = "spot"
        elif stated["side"] and stated["term"]:
            kind = stated["side"] + "_" + stated["term"]
        return dict(venue=venue, contract=raw_symbol, kind=kind,
                    settle=stated_settle.upper() if stated_settle else None,
                    exchange=raw_exchange, symbol=raw_symbol, version=VERSION)
    match = _SYMBOL.fullmatch(raw_symbol.upper())
    if not match:
        return None
    base, quote, settle, expiry = match.groups()
    if settle is None and stated["spot"] is True:
        kind, contract = "spot", f"{base}/{quote}"
    else:
        if settle is None:
            if quote not in _LEGACY_SETTLE:
                return None
            settle = quote
        if settle == quote:
            side = "linear"
        elif settle == base:
            side = "inverse"
        else:
            return None
        kind = side + ("_delivery" if expiry else "_perpetual")
        contract = f"{base}/{quote}:{settle}" + (f"-{expiry}" if expiry else "")
    if kind != "spot" and market:
        term_flag = "future" if expiry else "swap"
        if market.get(side) is False or market.get(term_flag) is False:
            return None
    if not _agrees(kind, stated):
        return None
    if stated_settle and (kind == "spot" or stated_settle.upper() != settle):
        return None
    # Each Binance account type lists only its own contracts.
    if venue == "binanceusdm" and not kind.startswith("linear"):
        return None
    if venue == "binancecoinm" and not kind.startswith("inverse"):
        return None
    return dict(venue="binance", contract=contract, kind=kind,
                settle=None if kind == "spot" else settle,
                exchange=raw_exchange, symbol=raw_symbol, version=VERSION)


def contract_key(exchange: Any, symbol: Any,
                 market: Optional[Mapping[str, Any]] = None) -> Optional[tuple]:
    found = contract_identity(exchange, symbol, market)
    return None if found is None else (found["venue"], found["contract"])


def identity_mismatch(expected: Optional[dict], found: Optional[dict]) -> Optional[str]:
    """Why ``found`` is not the contract ``expected`` names, or None when it is.

    ``wrong_exchange`` and ``wrong_symbol`` compare the canonical venue and
    contract; ``wrong_contract_type`` compares the kinds when both are known.
    """
    if expected is None or found is None:
        return "missing_identity"
    if expected["venue"] != found["venue"]:
        return "wrong_exchange"
    if expected["kind"] and found["kind"] and expected["kind"] != found["kind"]:
        return "wrong_contract_type"
    if expected["contract"] != found["contract"]:
        return "wrong_symbol"
    return None


def same_contract(exchange: Any, symbol: Any, other_exchange: Any, other_symbol: Any,
                  market: Optional[Mapping[str, Any]] = None) -> bool:
    """True only when both names identify one contract (``market`` describes the second)."""
    return identity_mismatch(contract_identity(exchange, symbol),
                             contract_identity(other_exchange, other_symbol, market)) is None

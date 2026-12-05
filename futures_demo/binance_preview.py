"""Binance USD-M demo order preview. Never submits to a matching engine."""
from __future__ import annotations
import argparse
import asyncio
from decimal import Decimal, ROUND_DOWN, ROUND_UP, InvalidOperation
from hashlib import sha256
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://demo-fapi.binance.com"
SYMBOLS = {"BTCUSDT": "BTC/USDT:USDT", "ETHUSDT": "ETH/USDT:USDT"}
D = Decimal
BUDGET = D("1")  # 1% of reference paper equity 100 USDT
NOTIONAL_CAP = D("100")
FEE = D("0.0006")  # conservative estimate per fill, not an exchange quote
SLIPPAGE = D("0.0005")  # estimate on stop fill, not a loss guarantee

class Reject(ValueError):
    """Input or market constraints forbid a preview."""

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _http(request):
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            code = int(json.loads(e.read(8192))["code"])
        except (ValueError, TypeError, KeyError, OverflowError):
            code = "unknown"
        raise Reject(f"Binance Demo HTTP {e.code}, error={code}") from None
    except (OSError, ValueError):
        raise Reject("Binance Demo network or response error") from None

def _get(path, **query):
    return _http(urllib.request.Request(HOST + path + "?" + urllib.parse.urlencode(query)))

def signed_test_order(params, key, secret, now_ms):
    if not key or not secret:
        raise Reject("Separate Binance Demo API credentials are required")
    body = urllib.parse.urlencode({**params, "timestamp": now_ms, "recvWindow": 3000})
    signature = hmac.new(secret.encode(), body.encode(), sha256).hexdigest()
    req = urllib.request.Request(
        HOST + "/fapi/v1/order/test",
        data=f"{body}&signature={signature}".encode(),
        headers={"X-MBX-APIKEY": key, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    result = _http(req)
    if result != {}:
        raise Reject("Unexpected response to Binance test-order request")
    return result

def dec(raw, *, positive=True):
    try:
        d = D(str(raw))
    except (ValueError, InvalidOperation):
        raise Reject("Invalid numeric data") from None
    if not d.is_finite() or abs(d) > D("1000000000000") or (positive and d <= 0):
        raise Reject("Invalid numeric data")
    return d

def quant(value, step, rounding):
    return (value / step).to_integral_value(rounding=rounding) * step

def fmt(v):
    return format(v, "f")

def rules_for(info, symbol):
    for row in info["symbols"]:
        if row["symbol"] == symbol and row["status"] == "TRADING" and row["contractType"] == "PERPETUAL" and row["quoteAsset"] == "USDT":
            return {f["filterType"]: f for f in row["filters"]}
    raise Reject("No USDT perpetual trading rules for this demo symbol")

def preview(symbol, side, entry, stop, tp, funding_pct, rules, bid, ask):
    if symbol not in SYMBOLS or side not in {"LONG", "SHORT"}:
        raise Reject("Only BTCUSDT/ETHUSDT, LONG or SHORT")
    entry, stop, tp, bid, ask = map(dec, (entry, stop, tp, bid, ask))
    funding = max(D(0), dec(funding_pct, positive=False)) / 100
    if funding > D("0.01") or bid >= ask:
        raise Reject("Invalid funding estimate or order book")
    px = rules["PRICE_FILTER"]
    step = dec(px["tickSize"])
    long = side == "LONG"
    entry = quant(entry, step, ROUND_DOWN if long else ROUND_UP)
    stop = quant(stop, step, ROUND_DOWN if long else ROUND_UP)
    tp = quant(tp, step, ROUND_DOWN if long else ROUND_UP)
    if not (stop < entry < tp if long else tp < entry < stop):
        raise Reject("Invalid entry/stop/TP geometry after tick rounding")
    if not (entry < ask if long else entry > bid):
        raise Reject("Retest limit would cross the demo book")
    if not all(dec(px["minPrice"]) <= p <= dec(px["maxPrice"]) for p in (entry, stop, tp)):
        raise Reject("Price outside demo exchange filters")
    cost = abs(entry - stop) + (entry + stop) * FEE + stop * SLIPPAGE + entry * funding
    lot = rules["LOT_SIZE"]
    qty = quant(min(BUDGET / cost, NOTIONAL_CAP / entry, dec(lot["maxQty"])),
                dec(lot["stepSize"]), ROUND_DOWN)
    if qty < dec(lot["minQty"]) or qty * entry < dec(rules["MIN_NOTIONAL"]["notional"]):
        raise Reject("Exchange minimum would exceed the demo risk or notional cap")
    order = {"symbol":symbol, "side":"BUY" if long else "SELL", "type":"LIMIT",
             "timeInForce":"GTX", "quantity":fmt(qty), "price":fmt(entry)}
    return {"entry_test_payload":order, "stop_preview":fmt(stop), "tp_preview":fmt(tp),
            "notional_usdt":fmt(entry * qty), "estimated_stop_loss_usdt":fmt(cost * qty),
            "submitted_to_matching_engine":False}

async def from_scanner(symbol):
    # Set before importing repo config. Scanner is market-data only for this command.
    os.environ.update(EXCHANGE_ID="binance", EXCHANGE_TESTNET="false",
                      EXCHANGE_API_KEY="", EXCHANGE_API_SECRET="",
                      LEARNING_ENABLED="false", AI_BRAIN_ENABLED="false", TRADING_MODE="HYBRID")
    from scanner_core import ScannerCore
    s = ScannerCore()
    try:
        return await s.run_cycle(symbols=[SYMBOLS[symbol]], record_learning=False)
    finally:
        await s.close()

def candidate(cycle, symbol):
    for x in cycle.trade_setups:
        p = x.trade_plan
        if (x.symbol in {SYMBOLS[symbol], SYMBOLS[symbol].split(":")[0]} and
                x.setup_grade == "A" and p and p.entry_basis != "immediate" and
                p.entry_low < p.entry_high and p.funding_applied):
            return p.side, p.entry, p.stop_loss, p.take_profit_1, p.funding_cost_pct
    return None

def run(args):
    if args.fixture and args.signed_test:
        raise Reject("Fixtures cannot make signed requests")
    if not args.fixture:
        cycle = asyncio.run(from_scanner(args.symbol))
        if not cycle.symbols_scanned:
            raise Reject("Scanner did not successfully evaluate the requested symbol")
        values = candidate(cycle, args.symbol)
        if values is None:
            return {"status":"no_eligible_setup", "submitted_to_matching_engine":False}
    rules = rules_for(_get("/fapi/v1/exchangeInfo"), args.symbol)
    book = _get("/fapi/v1/ticker/bookTicker", symbol=args.symbol)
    bid, ask = dec(book["bidPrice"]), dec(book["askPrice"])
    if args.fixture:
        mid = (bid + ask) / 2
        values = ("LONG", mid * D(".99"), mid * D(".975"), mid * D("1.02"), ".08")
    result = preview(args.symbol, *values, rules, bid, ask)
    result["status"] = "fixture_preview" if args.fixture else "unsigned_preview"
    if args.signed_test:
        signed_test_order(result["entry_test_payload"], os.getenv("BINANCE_DEMO_API_KEY"),
                          os.getenv("BINANCE_DEMO_API_SECRET"), int(_get("/fapi/v1/time")["serverTime"]))
        result["status"] = "signed_test_order_validated_no_fill"
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbol", choices=sorted(SYMBOLS), default="BTCUSDT")
    p.add_argument("--fixture", action="store_true", help="Synthetic setup against Demo public data")
    p.add_argument("--signed-test", action="store_true", help="Validates entry only; never opens a position")
    try:
        print(json.dumps(run(p.parse_args()), indent=2))
    except (Reject, KeyError, TypeError, InvalidOperation) as e:
        p.exit(2, f"Preview rejected: {e}\n")

if __name__ == "__main__":
    main()

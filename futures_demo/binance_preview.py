"""Binance USD-M demo order preview. Never submits to a matching engine."""
from __future__ import annotations
import argparse
import asyncio
from decimal import Decimal, ROUND_DOWN, ROUND_UP, InvalidOperation
import http.client
import json
import socket
import ssl
import os
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://demo-fapi.binance.com"
SYMBOLS = {"BTCUSDT": "BTC/USDT:USDT", "ETHUSDT": "ETH/USDT:USDT"}
MAX_QUOTE_AGE_MS = 2000
D = Decimal
BUDGET = D("1")  # 1% of reference paper equity 100 USDT
NOTIONAL_CAP = D("100")
FEE = D("0.0006")  # conservative estimate per fill, not an exchange quote
SLIPPAGE = D("0.0005")  # estimate on stop fill, not a loss guarantee

class Reject(ValueError):
    """Input or market constraints forbid a preview."""

class PublicReadError(Reject):
    def __init__(self, category, stage, *, elapsed_ms=None, status=None, error=None):
        self.diagnostics = dict(category=category, stage=stage, http_status=status, elapsed_ms=elapsed_ms)
        if error is not None:
            reason = getattr(error, 'reason', error)
            self.diagnostics.update(exception_class=type(error).__name__, reason_class=type(reason).__name__)
        detail = f' (HTTP {status})' if status is not None else ''
        super().__init__(f'Binance Demo {category} during {stage}{detail}')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _validate_request(request):
    url = urllib.parse.urlsplit(request.full_url)
    if (url.scheme != "https" or url.netloc != "demo-fapi.binance.com"
            or url.fragment or url.username or url.password):
        raise Reject("Only the exact Binance Demo HTTPS origin is permitted")
    query=urllib.parse.parse_qs(url.query)
    if (request.data is not None or any(k.lower() in {'x-mbx-apikey','authorization'} for k in request.headers)
            or any(k.lower() in {'signature','apikey','api_key','secret','recvwindow'} for k in query)):
        raise Reject('Only unsigned credential-free public requests are permitted')
    allowed = {"GET": {"/fapi/v1/exchangeInfo", "/fapi/v1/ticker/bookTicker", "/fapi/v1/time", "/fapi/v1/fundingRate"}}
    if url.path not in allowed.get(request.get_method(), set()):
        raise Reject("Endpoint is not on the non-matching Demo allowlist")
    if url.path == '/fapi/v1/ticker/bookTicker':
        query = urllib.parse.parse_qs(url.query, strict_parsing=True)
        if set(query) != {'symbol'} or len(query['symbol']) != 1 or query['symbol'][0] not in SYMBOLS:
            raise Reject('Book ticker requires one scoped BTC/ETH symbol')
    if url.path == '/fapi/v1/fundingRate':
        query=urllib.parse.parse_qs(url.query,strict_parsing=True)
        if set(query)!={'symbol','startTime','endTime','limit'} or any(len(v)!=1 for v in query.values()):
            raise Reject('Only scoped unsigned funding queries are permitted')
        start,end=int(query['startTime'][0]),int(query['endTime'][0])
        if (query['symbol'][0] not in SYMBOLS or query['limit']!=['1000']
                or not 0<=start<=end or end-start>7*86400000 or request.data is not None):
            raise Reject('Funding query exceeds the public Demo scope')



def _http(request):
    _validate_request(request)
    started = time.monotonic()
    stage, status = 'open', None
    def elapsed():
        return round((time.monotonic() - started) * 1000)
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
            status = response.status
            if status != 200:
                raise PublicReadError('http', stage, status=status, elapsed_ms=elapsed())
            stage = 'read'
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise PublicReadError('response_size', stage, status=status, elapsed_ms=elapsed())
    except urllib.error.HTTPError as error:
        error.close()
        raise PublicReadError('http', stage, status=error.code, elapsed_ms=elapsed()) from None
    except (OSError, http.client.HTTPException) as error:
        reason = getattr(error, 'reason', error)
        category = ('timeout' if isinstance(reason, TimeoutError) else
                    'dns' if isinstance(reason, socket.gaierror) else
                    'tls' if isinstance(reason, ssl.SSLError) else 'transport_unknown')
        raise PublicReadError(category, stage, elapsed_ms=elapsed(), status=status, error=error) from None
    try:
        return json.loads(raw)
    except ValueError as error:
        raise PublicReadError('parse', 'decode', elapsed_ms=elapsed(), status=status, error=error) from None


def _get(path, **query):
    return _http(urllib.request.Request(HOST + path + "?" + urllib.parse.urlencode(query)))

def signed_test_order(params, key, secret, now_ms):
    # Retained as a fail-closed compatibility entry point for this research phase.
    raise Reject("Signed requests disabled pending secure Demo provisioning and readiness checks")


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

def quote_times(event_ms, sent_ms, received_ms):
    # Only numeric epoch milliseconds may enter a receipt. Invalid payload
    # fields and strings are never copied out of the response.
    event_ms = event_ms if type(event_ms) is int and 0 < event_ms < 2**53 else None
    sent_ms = sent_ms if type(sent_ms) is int and 0 < sent_ms < 2**53 else None
    received_ms = received_ms if type(received_ms) is int and 0 < received_ms < 2**53 else None
    return dict(event_ms=event_ms, sent_ms=sent_ms, received_ms=received_ms,
                freshness_reference='local_receive_time', reference_ms=received_ms,
                event_age_ms=received_ms-event_ms if received_ms is not None and event_ms is not None else None,
                maximum_age_ms=MAX_QUOTE_AGE_MS)


def observe_quote(symbol):
    if symbol not in SYMBOLS:
        raise Reject("Only BTCUSDT/ETHUSDT")
    sent_ms, start = time.time_ns() // 1_000_000, time.monotonic_ns()
    try:
        book = _get("/fapi/v1/ticker/bookTicker", symbol=symbol)
    except PublicReadError as error:
        error.diagnostics.update(quote_times(None, sent_ms, None), reason_code=error.diagnostics['category'])
        raise
    received_ms = time.time_ns() // 1_000_000
    rtt_ms = (time.monotonic_ns() - start) / 1_000_000
    observed_time = book.get('time') if isinstance(book, dict) else None
    times = quote_times(observed_time, sent_ms, received_ms)

    def reject_quote(category, reason_code, error=None):
        rejected = PublicReadError(category, 'normalize', status=200, elapsed_ms=round(rtt_ms), error=error)
        rejected.diagnostics.update(times, reason_code=reason_code)
        return rejected

    try:
        bid, ask = dec(book["bidPrice"]), dec(book["askPrice"])
        bid_qty, ask_qty = (dec(book[k], positive=False) for k in ('bidQty', 'askQty'))
        event_ms, update = book['time'], book['lastUpdateId']
        if (book['symbol'] != symbol or bid >= ask or min(bid_qty, ask_qty) < 0
                or times['event_ms'] is None
                or type(update) is not int or update < 0):
            raise Reject('Invalid Demo quote')
    except (KeyError, ValueError, TypeError) as error:
        code = 'invalid_event_timestamp' if times['event_ms'] is None else 'invalid_quote_schema'
        raise reject_quote('schema', code, error) from None
    if received_ms < sent_ms:
        raise reject_quote('freshness', 'receive_clock_reversed')
    if event_ms > received_ms:
        raise reject_quote('freshness', 'event_after_receive')
    if received_ms - event_ms > MAX_QUOTE_AGE_MS:
        raise reject_quote('freshness', 'event_too_old')
    return {"type": "quote", "source": HOST, "symbol": symbol,
            "event_ms": event_ms, "sent_ms": sent_ms, "received_ms": received_ms,
            "request_rtt_ms": rtt_ms, "event_age_ms": received_ms - event_ms,
            "bid": fmt(bid), "ask": fmt(ask),
            "bid_qty": fmt(bid_qty),
            "ask_qty": fmt(ask_qty),
            "update_id": update}


def run(args):
    if args.signed_test:
        raise Reject("Signed CLI requests disabled pending secure Demo provisioning and readiness checks")
    if not args.fixture:
        cycle = asyncio.run(from_scanner(args.symbol))
        if not cycle.symbols_scanned:
            raise Reject("Scanner did not successfully evaluate the requested symbol")
        values = candidate(cycle, args.symbol)
        if values is None:
            return {"status":"no_eligible_setup", "submitted_to_matching_engine":False}
    rules = rules_for(_get("/fapi/v1/exchangeInfo"), args.symbol)
    quote = observe_quote(args.symbol)
    bid, ask = dec(quote["bid"]), dec(quote["ask"])
    if args.fixture:
        mid = (bid + ask) / 2
        values = ("LONG", mid * D(".99"), mid * D(".975"), mid * D("1.02"), ".08")
    result = preview(args.symbol, *values, rules, bid, ask)
    result["quote_observation"] = quote
    result["status"] = "fixture_preview" if args.fixture else "unsigned_preview"
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbol", choices=sorted(SYMBOLS), default="BTCUSDT")
    p.add_argument("--fixture", action="store_true", help="Synthetic setup against Demo public data")
    p.add_argument("--signed-test", action="store_true", help="Disabled in this research phase; always rejects before network")
    try:
        print(json.dumps(run(p.parse_args()), indent=2))
    except (Reject, KeyError, TypeError, InvalidOperation) as e:
        p.exit(2, f"Preview rejected: {e}\n")

if __name__ == "__main__":
    main()

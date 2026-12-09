"""One read-only observation of the Binance XAUUSDT perpetual mark price."""
import argparse
import json
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from futures_demo.binance_preview import HOST, NoRedirect

MARK_PATH = "/fapi/v1/premiumIndex?symbol=XAUUSDT"
SOURCE = "demo"
MAX_AGE_MS = 15_000


def observe():
    url = HOST + MARK_PATH
    request = urllib.request.Request(url, method="GET")
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("unexpected response origin or status")
        raw = response.read(8193)
    received = time.time_ns() // 1_000_000
    if len(raw) > 8192:
        raise ValueError("oversize response")
    row = json.loads(raw)
    if not isinstance(row, dict) or row.get("symbol") != "XAUUSDT":
        raise ValueError("missing XAUUSDT mark")
    stamp = row.get("time")
    if type(stamp) is not int or not 0 <= received - stamp <= MAX_AGE_MS:
        raise ValueError("missing, future or stale mark timestamp")
    value = row.get("markPrice")
    if not isinstance(value, str):
        raise ValueError("missing mark price")
    price = Decimal(value)
    if not price.is_finite() or price <= 0:
        raise ValueError("invalid mark price")
    return dict(symbol="XAUUSDT", instrument="gold perpetual", source=SOURCE,
                url=url, price_type="mark", price=value, unit="USDT/XAU",
                exchange_ms=stamp, received_ms=received)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch-gold", action="store_true")
    args = parser.parse_args(argv)
    if not args.watch_gold:
        print(json.dumps({"status": "disabled"}))
        return 0
    try:
        observation = observe()
    except urllib.error.HTTPError as exc:
        reason = f"HTTP {exc.code}"
        if exc.code == 400:
            # Only Binance's documented invalid-symbol code establishes absence.
            try:
                payload = json.loads(exc.read(8192))
                if isinstance(payload, dict) and payload.get("code") == -1121:
                    reason = "HTTP 400 invalid symbol (-1121)"
            except (OSError, ValueError):
                pass
    except (OSError, ValueError, InvalidOperation) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
    else:
        print(json.dumps(observation))
        return 0
    print(json.dumps(dict(status="unavailable", source=SOURCE, reason=reason)))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

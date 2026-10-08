"""Contract-scoped identity for research rows, independent of feature values."""


def contract_scope(row):
    exchange = str(row.get('exchange') or '').strip().lower()
    if exchange == 'binanceusdm':
        exchange = 'binance'
    symbol = str(row.get('symbol') or '').strip().upper().split(':', 1)[0]
    return exchange, symbol, str(row.get('timeframe') or '').strip().lower()


def setup_identity(row, *, time_field='event_time_ms'):
    return (*contract_scope(row), str(row.get('side') or '').upper(), int(row[time_field]))

"""Contract-scoped identity for research rows, independent of feature values."""


def _text(value):
    # DB scope columns are strings. Pandas NaN/NA from mixed legacy frames
    # must remain unknown, never become an apparent venue named "nan".
    return value.strip() if isinstance(value, str) else ''


def contract_scope(row):
    exchange = _text(row.get('exchange')).lower()
    if exchange == 'binanceusdm':
        exchange = 'binance'
    symbol = _text(row.get('symbol')).upper().split(':', 1)[0]
    return exchange, symbol, _text(row.get('timeframe')).lower()


def setup_identity(row, *, time_field='event_time_ms'):
    return (*contract_scope(row), str(row.get('side') or '').upper(), int(row[time_field]))

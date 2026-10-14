"""Arrival-order replay and isolated forward metrics for single-entry scalps.

Input JSONL contains setup events and quote events. Quote timestamps are never
sorted or rewritten. Output DB must be new to protect live paper history.
"""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from scalp_engine import ScalpRSISnapshot, ScalpSignal, ScalpTradePlan


def register_replay_setup(tracker, event):
    """Restore captured signal context before the first possible execution tick."""
    import pandas as pd

    received = int(event['received_ms'])
    symbol = str(event['symbol']).upper()
    metadata = event.get('metadata', {})
    history = event.get('history', [])
    frame = None
    if history:
        frame = pd.DataFrame(history).set_index('event_time_ms')
        frame.index = pd.to_datetime(frame.index, unit='ms', utc=True)
    bundle = SimpleNamespace(max_leverage=metadata.get('max_leverage'),
                             execution_rules=metadata.get('execution_rules', {}),
                             ohlcv={'5m': frame} if frame is not None else {})
    signal = ScalpSignal(symbol=symbol, tide=event.get('tide', 'BULLISH'),
                         rsi=ScalpRSISnapshot(), ripple_confirmed=event.get('confirmed', False),
                         confluence_factors=event.get('confluence_factors', []),
                         trade_plan=ScalpTradePlan(**event['plan']))
    report = tracker.register_scalp_setups(exchange=event.get('exchange', 'binance'),
        scalp_signals=[signal], now_ms=received, universe={symbol: bundle},
        ta_by_symbol={symbol: SimpleNamespace(as_of_ms=int(event.get('event_ms', received)))})
    # Scalp registration's shared sizing context currently only copies rules and
    # leverage. Preserve captured depth/funding instead of its absent defaults.
    for setup in report.get('new_setups', []):
        with tracker.store._connect() as conn:
            conn.execute('''UPDATE paper_trades SET funding_rate=?, funding_rate_mean=?,
                funding_interval_hours=?, next_funding_time_ms=?, spread_bps_at_signal=?,
                bid_depth_notional_at_signal=?, ask_depth_notional_at_signal=?,
                order_book_observed_at_ms=?, market_regime=? WHERE paper_trade_id=?''',
                (metadata.get('funding_rate'), metadata.get('funding_rate_mean'),
                 metadata.get('funding_interval_hours'), metadata.get('next_funding_time_ms'),
                 metadata.get('spread_bps'), metadata.get('bid_depth_notional'),
                 metadata.get('ask_depth_notional'), metadata.get('observed_at_ms'),
                 event.get('regime'), setup['paper_trade_id']))
    return report


def replay_events(tracker, events):
    counts = {"setups": 0, "quotes": 0, "filled": 0, "exited": 0, "rejected_quotes": 0, "blocked_entries": 0}
    previous_received = None
    for event in events:
        received = int(event['received_ms'])
        if previous_received is None:
            with tracker.store._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                account_id = tracker.portfolio.account_id
                dirty = conn.execute('SELECT 1 FROM paper_trades LIMIT 1').fetchone()
                for table in ('paper_portfolio_positions', 'paper_portfolio_events', 'paper_equity_peaks', 'paper_circuit_breaker_audit'):
                    dirty = dirty or conn.execute(f'SELECT 1 FROM {table} WHERE account_id=? LIMIT 1', (account_id,)).fetchone()
                account = conn.execute('SELECT * FROM paper_accounts WHERE account_id=?', (account_id,)).fetchone()
                if (dirty or account is None or account['realized_balance_usdt'] != account['initial_balance_usdt']
                        or account['equity_high_water_mark_usdt'] != account['initial_balance_usdt']
                        or account['circuit_breaker_state'] != 'ACTIVE'):
                    raise ValueError('Replay needs a pristine account and empty paper history')
                conn.execute('UPDATE paper_accounts SET started_at_ms=? WHERE account_id=?',
                             (received, tracker.portfolio.account_id))
        elif received < previous_received:
            raise ValueError('received_ms must preserve arrival order')
        previous_received = received
        if event['kind'] == 'setup':
            report = register_replay_setup(tracker, event)
            counts['setups'] += report['registered']
        elif event['kind'] == 'quote':
            report = tracker.update_with_live_prices({event['symbol']: event}, now_ms=received)
            counts['quotes'] += 1
            for key in ('filled', 'exited', 'rejected_quotes', 'blocked_entries'):
                counts[key] += report[key]
        else:
            raise ValueError('Unsupported replay event kind')
    return counts


def forward_report(store, *, min_fills=200, min_days=14):
    with store._connect() as conn:
        rows = conn.execute("""SELECT created_at_ms, fill_time_ms, exit_time_ms, net_r, cost_r
            FROM paper_trades WHERE strategy_type='SCALP' AND strategy_version='scalp-single-entry-v1'
            AND execution_model='bid-ask-single-entry-v1' ORDER BY created_at_ms""").fetchall()
        legacy = conn.execute('SELECT COUNT(*) FROM paper_trades WHERE dca_count>0').fetchone()[0]
    filled = [r for r in rows if r['fill_time_ms'] is not None]
    closed = [r for r in filled if r['exit_time_ms'] is not None and r['net_r'] is not None]
    days = (max(r['exit_time_ms'] or r['created_at_ms'] for r in rows) - min(r['created_at_ms'] for r in rows)) / 86400000 if rows else 0
    total_r = sum(r['net_r'] for r in closed)
    return {'strategy_version': 'scalp-single-entry-v1', 'execution_model': 'bid-ask-single-entry-v1',
            'setups': len(rows), 'filled': len(filled), 'closed': len(closed), 'observation_days': round(days, 3),
            'fill_rate': len(filled)/len(rows) if rows else None,
            'net_r_per_closed_trade': total_r/len(closed) if closed else None,
            'cost_r_total': sum(r['cost_r'] or 0 for r in closed), 'legacy_dca_trades': legacy,
            'minimum_closed_trades': min_fills, 'minimum_observation_days': min_days,
            'sample_gate_met': len(closed) >= min_fills and days >= min_days,
            'auto_promote': False, 'paper_only': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', help='Arrival-ordered setup/quote JSONL')
    parser.add_argument('--database', required=True, help='New replay DB; or existing DB with --report-only')
    parser.add_argument('--report-only', action='store_true')
    args = parser.parse_args()
    path = Path(args.database)
    if not args.report_only and (not args.events or path.exists()):
        parser.error('Replay requires --events and a new --database path')
    if args.report_only and not path.exists():
        parser.error('Report database does not exist')
    store = LearningStore(str(path))
    if not args.report_only:
        tracker = PaperTradeTracker(store)
        with open(args.events, encoding='utf-8') as stream:
            events = (json.loads(line) for line in stream if line.strip())
            print(json.dumps(replay_events(tracker, events)))
    print(json.dumps(forward_report(store), indent=2))


if __name__ == '__main__':
    main()

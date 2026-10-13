"""Causal policy comparisons using independent copies of the runtime ledger.

This evaluator never opens a supplied database or sorts the feed. Captured
opportunities are admitted by pure branch filters; all money comes from the
existing matcher and portfolio allocator. Synthetic reports cannot be evidence.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

import pandas as pd

from config import (
    LEARNING,
    LIVE_PRICES,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    TRADE_LIFECYCLE,
)
from config.execution import EXECUTION
from learning._live_matching import update_with_live_prices
from learning._portfolio_reporting import snapshot
from learning.data_quality import timeframe_to_milliseconds
from learning.execution_quotes import executable_quote
from learning.paper_trade_tracker import PaperTradeTracker
from learning.research_cohort import engine_fingerprint
from learning.scalp_replay import register_replay_setup
from learning.store import LearningStore

VERSION = 'economic-portfolio-v1'
DAY_MS = 86_400_000
CONFIGS = {'portfolio': PAPER_PORTFOLIO, 'learning': LEARNING,
           'execution': EXECUTION, 'tracker': PAPER_TRACKER, 'policy': TRADE_LIFECYCLE}
SETUP_METADATA = ('observed_at_ms', 'source', 'max_leverage', 'execution_rules',
                  'spread_bps', 'bid_depth_notional', 'ask_depth_notional',
                  'funding_rate', 'funding_interval_hours')


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_encoded(value).encode('utf-8')).hexdigest()


def _integer(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(name + ' must be a nonnegative integer')
    return value


def _configurations(contract):
    locked = contract.get('configs', contract)
    configs = {key: replace(default, **locked.get(key, {})) for key, default in CONFIGS.items()}
    for key in ('portfolio', 'learning', 'tracker'):
        configs[key].validate()
    if not configs['portfolio'].enabled or not configs['tracker'].enabled:
        raise ValueError('Economic replay requires enabled tracker and funded portfolio')
    for key in ('fee_bps_per_side', 'slippage_bps_per_side', 'funding_bps_per_8h'):
        value = getattr(configs['learning'], key)
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise ValueError('Invalid captured cost configuration: ' + key)
    if locked.get('live_prices', asdict(LIVE_PRICES)) != asdict(LIVE_PRICES):
        raise ValueError('Replay live mark staleness must match the runtime configuration')
    return configs


def _validate(events, contract, branches):
    cutoff = _integer(contract['as_of_ms'], 'as_of_ms')
    if contract.get('source') not in ('observed_feed', 'synthetic_fixture'):
        raise ValueError('source must distinguish observed_feed from synthetic_fixture')
    previous = -1
    missing = Counter()
    for event in events:
        received = _integer(event['received_ms'], 'received_ms')
        if received < previous:
            raise ValueError('received_ms must preserve arrival order')
        if received > cutoff:
            raise ValueError('Event arrived after the locked as_of_ms')
        previous = received
        kind = event['kind']
        if kind not in ('setup', 'quote', 'bar', 'funding'):
            raise ValueError('Unsupported economic replay event kind')
        source_time = event.get('funding_time_ms') if kind == 'funding' else event.get('event_ms')
        if source_time is None:
            missing[kind + '.event_ms'] += 1
        else:
            _integer(source_time, kind + '.event_ms')
            if source_time > cutoff or (kind != 'quote' and source_time > received):
                raise ValueError('Captured context contains future information')
        if kind == 'setup':
            metadata = event.get('metadata', {})
            for key in SETUP_METADATA:
                if metadata.get(key) is None:
                    missing['setup.' + key] += 1
            if metadata.get('observed_at_ms') is not None:
                observed = _integer(metadata['observed_at_ms'], 'metadata.observed_at_ms')
                if observed > min(received, int(event.get('event_ms', received))):
                    raise ValueError('Setup metadata was not observable at signal time')
            for bar in event.get('history', []):
                if int(bar['event_time_ms']) + 300_000 > int(event.get('event_ms', received)):
                    raise ValueError('Setup history contains an unclosed future candle')
        if kind == 'quote':
            for key in ('event_ms', 'update_id', 'bid_qty', 'ask_qty', 'source', 'exchange'):
                if event.get(key) is None:
                    missing['quote.' + key] += 1
        if (kind == 'bar' and source_time is not None
                and source_time + timeframe_to_milliseconds(event['timeframe']) > received):
            raise ValueError('Only closed causal bars may enter the replay store')
    for branch in branches:
        unknown = set(branch) - {'allowed_method', 'allowed_regime', 'geometry_key'}
        if unknown:
            raise ValueError('Branch policy cannot change common execution or capital: ' + str(sorted(unknown)))
    return dict(sorted(missing.items()))


def _admit(event, policy):
    for label in ('method', 'regime'):
        allowed = policy.get('allowed_' + label)
        if allowed is not None:
            allowed = [allowed] if isinstance(allowed, str) else allowed
            if event.get(label) not in allowed:
                return 'filtered_' + label
    return None


def _setup(event, policy, depth_multiplier):
    result = copy.deepcopy(event)
    geometry = policy.get('geometry_key')
    if geometry is not None:
        if geometry not in event.get('plan_variants', {}):
            return None
        result['plan'] = copy.deepcopy(event['plan_variants'][geometry])
    for key in ('bid_depth_notional', 'ask_depth_notional'):
        if result.get('metadata', {}).get(key) is not None:
            result['metadata'][key] *= depth_multiplier
    return result


def _percentiles(values):
    if not values:
        return {'p50': None, 'p95': None, 'p99': None}
    ordered = sorted(values)
    return {'p' + str(p): ordered[math.ceil(p / 100 * len(ordered)) - 1] for p in (50, 95, 99)}


def _feed_context(store, event):
    exchange, symbol = event.get('exchange', 'binance'), event['symbol']
    if event['kind'] == 'funding':
        store.append_funding_rates(exchange, symbol, [event])
    else:
        frame = pd.DataFrame([event]).set_index('event_ms')
        frame.index = pd.to_datetime(frame.index, unit='ms', utc=True)
        store.append_bars(exchange, symbol, event['timeframe'], frame)


def _ledger(tracker, labels, fill_received, close_received):
    with tracker.store._connect() as conn:
        positions = [dict(row) for row in conn.execute('''SELECT p.*, t.status AS tracker_status,
            t.signal_time_ms, t.fill_time_ms, t.partial_time_ms, t.exit_time_ms
            FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id)
            ORDER BY p.paper_trade_id''')]
        virtual = [dict(row) for row in conn.execute('''SELECT paper_trade_id, symbol, side,
            status, signal_time_ms, fill_time_ms, partial_time_ms, exit_time_ms,
            actual_entry_price, exit_price, gross_r, cost_r, net_r
            FROM paper_trades ORDER BY paper_trade_id''')]
    for row in positions:
        for key in ('created_at_ms', 'updated_at_ms'):
            row.pop(key, None)
        trade_id = row['paper_trade_id']
        row.update(labels.get(trade_id, {}))
        row['fill_received_ms'] = fill_received.get(trade_id)
        row['close_received_ms'] = close_received.get(trade_id)
    return positions, virtual


def _daily_blocks(events, ledgers):
    if not events:
        return []
    counts = Counter(event['received_ms'] // DAY_MS * DAY_MS for event in events if event['kind'] == 'setup')
    blocks = {day: {'block_start_ms': day, 'opportunity_count': counts[day],
                    'baseline_pnl_usdt': 0.0, 'candidate_pnl_usdt': 0.0,
                    'baseline_settlements': 0, 'candidate_settlements': 0}
              for day in range(events[0]['received_ms'] // DAY_MS * DAY_MS,
                               events[-1]['received_ms'] // DAY_MS * DAY_MS + 1, DAY_MS)}
    for name, ledger in ledgers.items():
        for row in ledger:
            if row['allocation_status'] == 'CLOSED':
                day = row['close_received_ms'] // DAY_MS * DAY_MS
                if day in blocks:
                    blocks[day][name + '_pnl_usdt'] += row['net_pnl_usdt']
                    blocks[day][name + '_settlements'] += 1
    return list(blocks.values())


def _metrics(ledger, virtual, curve, events, initial):
    funded = [row for row in ledger if row['allocation_status'] in ('OPEN', 'CLOSED')]
    closed = [row for row in funded if row['allocation_status'] == 'CLOSED']
    pnl = [row['net_pnl_usdt'] for row in closed]
    positive, negative = sum(max(0, value) for value in pnl), -sum(min(0, value) for value in pnl)
    filled = [row for row in virtual if row['fill_time_ms'] is not None]
    peak, drawdown = initial, 0.0
    for point in curve:
        if point['equity_usdt'] is not None:
            peak = max(peak, point['equity_usdt'])
            drawdown = max(drawdown, (peak - point['equity_usdt']) / peak * 100)
    blocks = _daily_blocks(events, {'baseline': ledger})
    daily = sorted(block['baseline_pnl_usdt'] / initial * 100 for block in blocks)
    tail = daily[:max(1, math.ceil(len(daily) * .05))]
    equity = curve[-1]['equity_usdt'] if curve else initial
    return {'initial_capital_usdt': initial, 'net_pnl_usdt': sum(pnl),
            'return_pct': sum(pnl) / initial * 100, 'equity_usdt': equity,
            'equity_return_pct': (equity / initial - 1) * 100 if equity is not None else None,
            'max_drawdown_pct': drawdown if all(p['equity_usdt'] is not None for p in curve) else None,
            'cvar_95_pct': max(0, -sum(tail) / len(tail)) if len(daily) >= 20 else None,
            'profit_factor': positive / negative if negative else None,
            'expectancy_usdt': sum(pnl) / len(pnl) if pnl else None,
            'registered_setups': len(virtual), 'virtual_fills': len(filled),
            'funded_fills': len(funded), 'closed_positions': len(closed),
            'open_positions': len(funded) - len(closed),
            'fill_rate': len(filled) / len(virtual) if virtual else None,
            'allocation_rate': len(funded) / len(filled) if filled else None,
            'observation_days': (events[-1]['received_ms'] - events[0]['received_ms']) / DAY_MS if events else 0,
            'net_cost_usdt': sum(row['cost_usdt'] for row in closed),
            'turnover_usdt': sum(row['notional_usdt'] for row in funded) + sum(
                row['quantity'] * row['exit_price'] for row in closed),
            'margin_peak_usdt': max((p['reserved_margin_usdt'] for p in curve), default=0),
            'risk_peak_usdt': max((p['total_open_risk_usdt'] for p in curve), default=0),
            'signal_to_fill_ms': _percentiles([row['fill_received_ms'] - row['signal_time_ms'] for row in funded])}


def _run(events, directory, configs, branch, missing, contract, extra_bps, latency_ms, depth_multiplier):
    costs = replace(configs['learning'], database_path=str(directory / 'ledger.db'),
                    slippage_bps_per_side=configs['learning'].slippage_bps_per_side + extra_bps / 2)
    store = LearningStore(costs.database_path)
    tracker = PaperTradeTracker(store, configs['tracker'], configs['policy'], costs, configs['portfolio'])
    first = events[0]['received_ms'] if events else contract['as_of_ms']
    with store._connect() as conn:
        conn.execute('UPDATE paper_accounts SET started_at_ms=? WHERE account_id=?',
                     (first, tracker.portfolio.account_id))
    labels, fill_received, close_received, latest = {}, {}, {}, {}
    rejections = Counter()
    curve = []
    for event in events:
        clock = event['received_ms'] + latency_ms
        kind = event['kind']
        if kind == 'setup':
            reason = _admit(event, branch)
            setup = _setup(event, branch, depth_multiplier)
            if reason or setup is None:
                rejections[reason or 'missing_captured_geometry'] += 1
            else:
                result = register_replay_setup(tracker, setup)
                for key in ('invalid', 'duplicate', 'blocked_active'):
                    rejections[key] += result.get(key, 0)
                for row in result.get('new_setups', []):
                    labels[row['paper_trade_id']] = {'method': event.get('method'), 'regime': event.get('regime')}
        elif kind in ('bar', 'funding'):
            _feed_context(store, event)
        else:
            quote = dict(event)
            for key in ('bid_qty', 'ask_qty'):
                if quote.get(key) is not None:
                    quote[key] *= depth_multiplier
            # Same wire validation and monotone contract cursor as the worker.
            acceptance = replace(configs['execution'], quote_max_age_ms=max(
                configs['execution'].quote_max_age_ms, configs['execution'].exit_quote_max_age_ms))
            quote = executable_quote(quote, clock, acceptance)
            key = (event.get('exchange', 'binance'), event['symbol'])
            previous = latest.get(key)
            if quote is None or (previous and (quote['event_ms'] < previous['event_ms']
                                               or quote['update_id'] <= previous['update_id'])):
                rejections['invalid_or_out_of_order_quote'] += 1
            else:
                latest[key] = quote
                result = update_with_live_prices(tracker, {event['symbol']: quote}, now_ms=clock,
                                                 execution_config=configs['execution'])
                rejections['rejected_quotes'] += result['rejected_quotes']
                for blocked in result['entry_blocks']:
                    rejections[blocked['reason']] += 1
                for transition in result['transitions']:
                    trade_id = transition['paper_trade_id']
                    if transition['event_type'] == 'ENTRY_FILLED':
                        fill_received.setdefault(trade_id, clock)
                with store._connect() as conn:
                    for row in conn.execute("SELECT paper_trade_id FROM paper_portfolio_positions WHERE allocation_status='CLOSED'"):
                        close_received.setdefault(row['paper_trade_id'], clock)
        state = snapshot(tracker.portfolio, now_ms=clock)
        curve.append({'received_ms': event['received_ms'], 'evaluated_ms': clock,
                      'equity_usdt': state['equity_usdt'] if not state['missing_marks'] else None,
                      'realized_balance_usdt': state['realized_balance_usdt'],
                      'reserved_margin_usdt': state['reserved_margin_usdt'],
                      'total_open_risk_usdt': state['open_risk_usdt'],
                      'missing_marks': state['missing_marks']})
    ledger, virtual = _ledger(tracker, labels, fill_received, close_received)
    for row in ledger:
        if row['allocation_status'] not in ('OPEN', 'CLOSED'):
            rejections[row['allocation_status']] += 1
    metrics = _metrics(ledger, virtual, curve, events, configs['portfolio'].initial_balance_usdt)
    blockers = []
    if contract['source'] != 'observed_feed':
        blockers.append('synthetic_source')
    if missing:
        blockers.append('missing_capture_metadata')
    if metrics['open_positions']:
        blockers.append('unsettled_funded_positions')
    if any(point['missing_marks'] for point in curve):
        blockers.append('missing_portfolio_marks')
    if rejections['missing_captured_geometry']:
        blockers.append('missing_captured_geometry')
    if metrics['funded_fills']:
        blockers.append('runtime_funding_is_context_estimate')
    return {'metrics': metrics, 'ledger': ledger, 'ledger_hash': _hash(ledger),
            'equity_curve': curve, 'virtual_outcomes': virtual,
            'rejections': dict(sorted((k, v) for k, v in rejections.items() if v)),
            'coverage': {'blocking_reasons': blockers, 'eligible_for_economic_evidence': not blockers,
                         'events': len(events), 'setup_events': sum(e['kind'] == 'setup' for e in events),
                         'quote_events': sum(e['kind'] == 'quote' for e in events),
                         'missing_metadata': missing, 'source': contract['source'],
                         'open_positions': metrics['open_positions']},
            'semantics': {'funding': 'runtime_context_estimate', 'partial_margin_release': 'terminal_settlement',
                          'spread': 'executable_bid_ask_only', 'cost_stress': 'extra_slippage_bps_per_side'}}


def replay_portfolios(events, *, output_directory, baseline, candidate, contract):
    """Replay one locked feed into two new funded ledgers per registered scenario."""
    events, contract = copy.deepcopy(list(events)), copy.deepcopy(contract)
    baseline, candidate = copy.deepcopy(baseline), copy.deepcopy(candidate)
    configs = _configurations(contract)
    missing = _validate(events, contract, (baseline, candidate))
    stress = contract.get('stress', {})
    latency = _integer(stress.get('latency_ms', 0), 'stress.latency_ms')
    depth = float(stress.get('depth_multiplier', 1.0))
    if not math.isfinite(depth) or not 0 < depth <= 1:
        raise ValueError('stress.depth_multiplier must be in (0, 1]')
    path = Path(output_directory).resolve()
    if path.suffix.lower() in ('.db', '.sqlite', '.sqlite3'):
        raise ValueError('Output must be a new directory, never a database path')
    path.mkdir(parents=True, exist_ok=False)
    effective = {key: asdict(value) for key, value in configs.items()}
    effective['learning']['database_path'] = 'isolated-ledger'
    effective['live_prices'] = asdict(LIVE_PRICES)
    report = {'version': VERSION, 'contract_hash': _hash({'contract': contract, 'baseline': baseline, 'candidate': candidate}),
              'cohort_hash': _hash(events), 'config_hash': _hash(effective), 'engine_hash': engine_fingerprint(),
              'source': contract['source'], 'scope': contract.get('scope'), 'as_of_ms': contract['as_of_ms'],
              'effective_configs': effective, 'branch_policies': {'baseline': baseline, 'candidate': candidate},
              'branches': {}, 'stress': [], 'auto_promote': False, 'paper_only': True}
    for extra in (0, 6, 12):
        scenario = {}
        for name, branch in (('baseline', baseline), ('candidate', candidate)):
            directory = path / ('base' if extra == 0 else f'stress-{extra}') / name
            directory.mkdir(parents=True)
            scenario[name] = _run(events, directory, configs, branch, missing, contract, extra,
                                  latency if extra else 0, depth if extra else 1)
        if extra == 0:
            report['branches'] = scenario
        else:
            report['stress'].append({'extra_roundtrip_bps': extra, 'latency_ms': latency,
                                     'depth_multiplier': depth, 'branches': scenario})
    report['paired_blocks'] = _daily_blocks(events, {k: v['ledger'] for k, v in report['branches'].items()})
    blockers = sorted({reason for branch in report['branches'].values() for reason in branch['coverage']['blocking_reasons']})
    if not events:
        blockers.append('empty_cohort')
    if 'latency_ms' not in stress or 'depth_multiplier' not in stress:
        blockers.append('latency_or_depth_stress_not_registered')
    report['coverage'] = {'blocking_reasons': blockers, 'eligible_for_economic_evidence': not blockers,
                          'events': len(events), 'setup_events': sum(e['kind'] == 'setup' for e in events),
                          'quote_events': sum(e['kind'] == 'quote' for e in events), 'missing_metadata': missing,
                          'source': contract['source']}
    (path / 'report.json').write_text(_encoded(report), encoding='utf-8')
    return report

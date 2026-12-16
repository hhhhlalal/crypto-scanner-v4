"""Causal policy comparisons using independent copies of the runtime ledger.

This evaluator never opens a supplied database or sorts the feed. Captured
opportunities are admitted by pure branch filters; all money comes from the
existing matcher and portfolio allocator. Synthetic reports cannot be evidence.
"""
from __future__ import annotations

from learning.execution.partial_exit import applied_fraction
from learning.portfolio import account_ledger
from learning.portfolio import funding_settlement
from learning.research import opportunity_accounting
from learning.research import opportunity_ranking
from learning.research import replay_policy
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
from learning.tracking.live_matching import update_with_live_prices
from learning.portfolio.reporting import snapshot
from learning.tracking.helpers import _canonical_symbol
from learning.data_quality import timeframe_to_milliseconds
from learning.execution.quotes import executable_quote
from learning.paper_trade_tracker import PaperTradeTracker
from learning.research.cohort import engine_fingerprint
from learning.scalp_replay import register_replay_setup
from learning.store import LearningStore

VERSION = 'economic-portfolio-v1'
DAY_MS = 86_400_000
CONFIGS = {'portfolio': PAPER_PORTFOLIO, 'learning': LEARNING,
           'execution': EXECUTION, 'tracker': PAPER_TRACKER, 'policy': TRADE_LIFECYCLE}
COST_SEMANTICS = {'funding': 'runtime_context_estimate', 'spread': 'executable_bid_ask_only',
                  'slippage': 'configured_model', 'partial_margin_release': 'terminal_settlement',
                  'stress': 'extra_slippage_per_side_with_quote_latency_and_depth'}
FINANCIAL_HASH_FIELDS = ('engine_hash', 'config_hash', 'cost_hash')
SETUP_METADATA = ('observed_at_ms', 'source', 'max_leverage', 'execution_rules',
                  'spread_bps', 'bid_depth_notional', 'ask_depth_notional',
                  'funding_rate', 'funding_interval_hours')


def verify_portfolio_report(report):
    """Verify a saved content hash; this is not an origin authentication signature."""
    unsigned = {key: value for key, value in report.items() if key != 'report_hash'}
    if report.get('version') != VERSION or report.get('report_hash') != _hash(unsigned):
        raise ValueError('Portfolio report integrity check failed')
    for branch in report['branches'].values():
        if branch.get('ledger_hash') != _hash(branch['ledger']):
            raise ValueError('Funded ledger integrity check failed')
    return True


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_encoded(value).encode('utf-8')).hexdigest()


def effective_financial_configs(configs=None, *, live_prices=None):
    """Use the report projection for deployment binding; ignore only ledger location."""
    if configs is None:
        configs = {'portfolio': PAPER_PORTFOLIO, 'learning': LEARNING,
                   'execution': EXECUTION, 'tracker': PAPER_TRACKER, 'policy': TRADE_LIFECYCLE}
    effective = {key: copy.deepcopy(value) if isinstance(value, dict) else asdict(value)
                 for key, value in configs.items()}
    effective['learning']['database_path'] = 'isolated-ledger'
    value = LIVE_PRICES if live_prices is None else live_prices
    effective['live_prices'] = copy.deepcopy(value) if isinstance(value, dict) else asdict(value)
    return effective


def portfolio_cost_fingerprint(configs, semantics):
    learning = configs.get('learning', {})
    return _hash({'learning': {key: learning.get(key) for key in
        ('fee_bps_per_side', 'slippage_bps_per_side', 'funding_bps_per_8h')},
        'execution': configs.get('execution'), 'semantics': semantics})


def current_financial_binding():
    """Hash the full runtime engine and common financial configuration off-path."""
    effective = effective_financial_configs()
    return {'engine_hash': engine_fingerprint(), 'config_hash': _hash(effective),
            'cost_hash': portfolio_cost_fingerprint(effective, COST_SEMANTICS)}


def _input_hashes(events, contract, baseline, candidate, manifest):
    # Preserve both v1 encodings without constructing an entire JSON array or file in RAM.
    dataset, array = hashlib.sha256(), hashlib.sha256(b'[')
    for index, event in enumerate(events):
        raw = _encoded(event).encode()
        dataset.update(raw + b'\n')
        if index:
            array.update(b',')
        array.update(raw)
    array.update(b']')
    dataset_hash = dataset.hexdigest()
    contract_hash = _hash(contract)
    engine_hash = engine_fingerprint()
    event_hash = array.hexdigest()
    if manifest is not None:
        unsigned = {key: value for key, value in manifest.items() if key != 'cohort_hash'}
        if (manifest.get('format') != 'portfolio-cohort-v1'
                or manifest.get('cohort_hash') != _hash(unsigned)
                or manifest.get('contract') != contract
                or manifest.get('contract_hash') != contract_hash
                or manifest.get('dataset_hash') != dataset_hash
                or manifest.get('events') != len(events)
                or manifest.get('engine_hash') != engine_hash):
            raise ValueError('Locked cohort integrity or engine check failed')
    return {'contract_hash': contract_hash, 'dataset_hash': dataset_hash,
            'cohort_hash': manifest['cohort_hash'] if manifest else event_hash,
            'event_hash': event_hash, 'engine_hash': engine_hash,
            'comparison_hash': _hash({'contract': contract, 'baseline': baseline, 'candidate': candidate}),
            'sealed_cohort': manifest is not None}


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
    if contract.get('source') not in ('observed_feed', 'synthetic_fixture', 'prospective_capture'):
        raise ValueError('Explicit observed, prospective, or synthetic provenance is required')
    previous = -1
    missing = Counter()
    settlements = {}
    for event in events:
        received = _integer(event['received_ms'], 'received_ms')
        if received < previous:
            raise ValueError('received_ms must preserve arrival order')
        if received > cutoff:
            raise ValueError('Event arrived after the locked as_of_ms')
        previous = received
        kind = event['kind']
        if kind not in ('setup', 'opportunity', 'quote', 'bar', 'funding', 'funding_coverage', 'gap'):
            raise ValueError('Unsupported economic replay event kind')
        if kind in ('gap', 'funding_coverage'):
            start = _integer(event['start_ms'], kind + '.start_ms')
            end = _integer(event['end_ms'], kind + '.end_ms')
            if end < start or end > received:
                raise ValueError('Coverage or gap bounds must be causal and ordered')
            if kind == 'gap':
                missing['feed.explicit_gap'] += 1
            elif not event.get('source'):
                missing['funding_coverage.source'] += 1
            continue
        source_time = event.get('funding_time_ms') if kind == 'funding' else event.get('event_ms')
        if source_time is None:
            missing[kind + '.event_ms'] += 1
        else:
            _integer(source_time, kind + '.event_ms')
            if source_time > cutoff or (kind != 'quote' and source_time > received):
                raise ValueError('Captured context contains future information')
        if kind == 'opportunity' and event.get('status') != 'accepted':
            if str(event.get('status', '')).startswith('missing'):
                missing['opportunity.' + event['status']] += 1
            continue
        if kind in ('setup', 'opportunity'):
            metadata = event.get('metadata', {})
            if not isinstance(metadata, dict):
                raise ValueError('Setup metadata must be an object')
            if metadata.get('execution_rules') is not None and not isinstance(metadata['execution_rules'], dict):
                raise ValueError('Captured execution rules must be an object')
            if not event.get('plan'):
                missing['setup.plan'] += 1
            for key in SETUP_METADATA:
                if metadata.get(key) is None:
                    missing['setup.' + key] += 1
            for label in ('method', 'regime'):
                if not event.get(label):
                    missing['setup.' + label] += 1
            if metadata.get('execution_rules') == {}:
                missing['setup.execution_rules'] += 1
            for key in ('max_leverage', 'spread_bps', 'bid_depth_notional', 'ask_depth_notional',
                        'funding_rate', 'funding_interval_hours'):
                value = metadata.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                          or not math.isfinite(value)):
                    raise ValueError('Captured setup metadata must be finite: ' + key)
            if metadata.get('max_leverage') is not None and metadata['max_leverage'] < 1:
                raise ValueError('Captured leverage must be at least 1')
            if metadata.get('funding_interval_hours') is not None and metadata['funding_interval_hours'] <= 0:
                raise ValueError('Captured funding interval must be positive')
            if metadata.get('observed_at_ms') is not None:
                observed = _integer(metadata['observed_at_ms'], 'metadata.observed_at_ms')
                if observed > min(received, int(event.get('event_ms', received))):
                    raise ValueError('Setup metadata was not observable at signal time')
            for bar in event.get('history', []):
                if int(bar['event_time_ms']) + 300_000 > int(event.get('event_ms', received)):
                    raise ValueError('Setup history contains an unclosed future candle')
        if kind == 'funding':
            rate = event.get('funding_rate')
            if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate):
                raise ValueError('Funding settlement needs a finite observed rate')
            venue = event.get('exchange', 'binance')
            key = ('binance' if venue == 'binanceusdm' else venue,
                   event['symbol'].upper().split(':', 1)[0], source_time)
            if key in settlements and settlements[key] != rate:
                raise ValueError('Conflicting captured funding settlement')
            settlements[key] = rate
        if kind == 'quote':
            for key in ('event_ms', 'update_id', 'bid_qty', 'ask_qty', 'source', 'exchange'):
                if event.get(key) is None:
                    missing['quote.' + key] += 1
        if (kind == 'bar' and source_time is not None
                and source_time + timeframe_to_milliseconds(event['timeframe']) > received):
            raise ValueError('Only closed causal bars may enter the replay store')
        if kind == 'bar' and event.get('timeframe') == '1m':
            from learning.capture.market_observatory import valid_candle
            if not valid_candle({**event, 'event_time_ms': source_time}):
                raise ValueError('Invalid confirmation candle')
    _integer(contract.get('order_latency_ms', 0), 'order_latency_ms')
    _integer(contract.get('stress', {}).get('order_latency_ms', 0), 'stress.order_latency_ms')
    for branch in branches:
        unknown = set(branch) - {'allowed_method', 'allowed_regime', 'geometry_key',
                                 *opportunity_ranking.POLICY_KEYS, *replay_policy.POLICIES}
        if unknown:
            raise ValueError('Branch policy cannot change common execution or capital: ' + str(sorted(unknown)))
        opportunity_ranking.validate_policy(branch)
        replay_policy.validate(branch)
        for key in ('allowed_method', 'allowed_regime'):
            allowed = branch.get(key)
            if allowed is not None and not (isinstance(allowed, str) or
                    isinstance(allowed, list) and all(isinstance(item, str) for item in allowed)):
                raise ValueError('Branch admission filters must contain captured string labels')
    return dict(sorted(missing.items()))


def _admit(event, policy):
    if policy.get('regime_filter'):
        reason = replay_policy.regime_block(event)
        if reason:
            return reason
    for label in ('method', 'regime'):
        allowed = policy.get('allowed_' + label)
        if allowed is not None:
            allowed = [allowed] if isinstance(allowed, str) else allowed
            captured = event.get(label)
            if label == 'regime' and isinstance(captured, dict):
                captured = captured.get('regime')
            if captured not in allowed:
                return 'filtered_' + label
    return None


def _setup(event, policy, depth_multiplier):
    if not event.get('plan'):
        return None
    result = copy.deepcopy(event)
    if isinstance(result.get('regime'), dict):
        result['regime'] = result['regime'].get('regime')
    if event['kind'] == 'opportunity':
        result['confirmed'] = event.get('status') == 'accepted'
    geometry = policy.get('geometry_key')
    if policy.get('stop_rule') == 'structure':
        result['plan'] = replay_policy.structure_plan(event)
        if not result['plan']:
            return None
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
        # P0.1: a captured settlement is known when the feed received it, never when
        # this replay happens to run (#152). Normal ingestion keeps the machine clock.
        store.append_funding_rates(exchange, symbol, [event],
                                   source=str(event.get('source') or 'economic_replay'),
                                   replay_received_ms=int(event['received_ms']))
    else:
        frame = pd.DataFrame([event]).set_index('event_ms')
        frame.index = pd.to_datetime(frame.index, unit='ms', utc=True)
        store.append_bars(exchange, symbol, event['timeframe'], frame)


def _ledger(tracker, labels, fill_received, close_received):
    with tracker.store._connect() as conn:
        positions = [dict(row) for row in conn.execute('''SELECT p.*, t.status AS tracker_status,
            t.signal_time_ms, t.fill_time_ms, t.partial_time_ms, t.exit_time_ms,
            t.exchange, t.partial_tp_fraction, t.partial_fraction_applied, t.partial_exit_price
            FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id)
            ORDER BY p.paper_trade_id''')]
        # A fill and its exit can share a millisecond. The entry id is a hash,
        # so only use it to break ties after accounting for the reservation.
        tranches = {}
        for trade_id, kind, occurred, metadata in conn.execute(
                '''SELECT paper_trade_id, kind, occurred_at_ms, metadata_json FROM paper_account_ledger
                   WHERE account_id=? AND kind IN ('RESERVE', 'RELEASE') AND paper_trade_id IS NOT NULL
                   ORDER BY occurred_at_ms, CASE kind WHEN 'RESERVE' THEN 0 ELSE 1 END, entry_id''',
                (tracker.portfolio.account_id,)):
            data = json.loads(metadata or '{}')
            if kind == 'RESERVE':
                tranches[trade_id] = {'reserved_at_ms': int(occurred),
                                      'margin_usdt': float(data.get('margin_usdt') or 0.0), 'releases': []}
            elif trade_id in tranches and data.get('released_margin_usdt') is not None:
                tranches[trade_id]['releases'].append([int(occurred), float(data['released_margin_usdt'])])
        virtual = [dict(row) for row in conn.execute('''SELECT paper_trade_id, symbol, side,
            status, signal_time_ms, fill_eligible_at_ms, fill_time_ms, partial_time_ms, exit_time_ms,
            terminal_at_ms, terminal_known_at_ms,
            actual_entry_price, exit_price, gross_r, cost_r, net_r
            FROM paper_trades ORDER BY paper_trade_id''')]
    for row in positions:
        for key in ('created_at_ms', 'updated_at_ms'):
            row.pop(key, None)
        trade_id = row['paper_trade_id']
        row.update(labels.get(trade_id, {}))
        row['fill_received_ms'] = fill_received.get(trade_id)
        row['close_received_ms'] = close_received.get(trade_id)
        if trade_id in tranches:
            row['margin_tranches'] = tranches[trade_id]
    return positions, virtual


def _settled_results(conn, account_id, ledger):
    """R2a: closed positions carry their settled result from ``trade_outcomes``.

    ``net_pnl_usdt`` stays the figure fixed at the close (what a decision saw);
    ``settled_net_pnl_usdt`` adds rows known later, such as funding settlements published
    after the close. Settled reports read the second.
    """
    outcomes = {item['paper_trade_id']: item for item in
                account_ledger.trade_outcomes(conn, account_id, as_of_ms=2**62)}
    rows = []
    for row in ledger:
        row = dict(row)
        if row['allocation_status'] == 'CLOSED':
            outcome = outcomes.get(str(row['paper_trade_id']))
            adjusted = bool(outcome and outcome['adjusted'])
            # Without rows known after the close the settled result is the close result;
            # reconcile_branch checks the two against each other within tolerance.
            row['settled_net_pnl_usdt'] = (outcome['net_usdt'] if adjusted
                                           else float(row['net_pnl_usdt'] or 0.0))
            row['adjusted_after_close'] = adjusted
        rows.append(row)
    return rows


def _settled_pnl(row):
    value = row.get('settled_net_pnl_usdt')
    return row['net_pnl_usdt'] if value is None else value


def _exit_turnover(row):
    fraction = applied_fraction(row) if row['partial_time_ms'] is not None else 0
    partial = row['partial_exit_price'] or row['exit_price']
    return row['quantity'] * (fraction * partial + (1 - fraction) * row['exit_price'])


def _funding_diagnostics(events, ledger, cost_model):
    """Audit captured settlements without changing runtime money or capital reuse.

    A range receipt is required to distinguish no payment from missing history.
    Partial exposure is reduced after the partial source timestamp; a settlement
    exactly at that timestamp is charged before the partial fill.
    """
    def key(exchange, symbol):
        return ('binance' if exchange == 'binanceusdm' else exchange, symbol.upper().split(':', 1)[0])

    rates, ranges = {}, {}
    for event in events:
        if event['kind'] not in ('funding', 'funding_coverage'):
            continue
        contract_key = key(event.get('exchange', 'binance'), event['symbol'])
        if event['kind'] == 'funding_coverage':
            if event.get('source'):
                ranges.setdefault(contract_key, []).append((event['start_ms'], event['end_ms']))
        else:
            settlement = (contract_key, event['funding_time_ms'])
            if settlement in rates and rates[settlement] != event['funding_rate']:
                raise ValueError('Conflicting captured funding settlement')
            rates[settlement] = event['funding_rate']
    result = []
    for row in ledger:
        if row['allocation_status'] != 'CLOSED':
            continue
        contract_key = key(row['exchange'], row['symbol'])
        start, end = row['fill_time_ms'], row['exit_time_ms']
        covered_until = start
        for left, right in sorted(ranges.get(contract_key, [])):
            if left <= covered_until:
                covered_until = max(covered_until, right)
        covered = covered_until >= end
        settlements = [(stamp, rate) for (venue, stamp), rate in rates.items()
                       if venue == contract_key and start < stamp <= end]
        weighted_sum = sum(rate * (1 - applied_fraction(row)
                           if row['partial_time_ms'] is not None and stamp > row['partial_time_ms'] else 1)
                           for stamp, rate in settlements)
        funding_pct = cost_model.funding_cost_pct(0, side=row['side'],
            realized_funding_rate_sum_long=weighted_sum) if covered else None
        result.append({'paper_trade_id': row['paper_trade_id'], 'entry_time_ms': start,
                       'exit_time_ms': end, 'settlement_count': len(settlements),
                       'coverage': 'complete_range_receipt' if covered else 'missing_range_receipt',
                       'realized_funding_rate_sum_long': weighted_sum if covered else None,
                       'historical_funding_cost_usdt': row['notional_usdt'] * funding_pct / 100
                       if funding_pct is not None else None,
                       'authoritative_for_ledger': False})
    return {'positions': result, 'complete_positions': sum(r['historical_funding_cost_usdt'] is not None for r in result),
            'missing_positions': sum(r['historical_funding_cost_usdt'] is None for r in result),
            'historical_funding_cost_usdt': sum(r['historical_funding_cost_usdt'] for r in result)
            if result and all(r['historical_funding_cost_usdt'] is not None for r in result) else None,
            'ledger_model': 'runtime_context_estimate', 'authoritative_for_ledger': False}


def _daily_blocks(events, ledgers):
    if not events:
        return []
    opportunities = {}
    for index, event in enumerate(events):
        if event['kind'] in ('setup', 'opportunity'):
            opportunities.setdefault(event.get('opportunity_id', index), event['received_ms'] // DAY_MS * DAY_MS)
    counts = Counter(opportunities.values())
    last_close = max((row['close_received_ms'] for ledger in ledgers.values() for row in ledger
                      if row['allocation_status'] == 'CLOSED'), default=events[-1]['received_ms'])
    blocks = {day: {'block_start_ms': day, 'opportunity_count': counts[day],
                    'baseline_pnl_usdt': 0.0, 'candidate_pnl_usdt': 0.0,
                    'baseline_settlements': 0, 'candidate_settlements': 0}
              for day in range(events[0]['received_ms'] // DAY_MS * DAY_MS,
                               max(last_close, events[-1]['received_ms']) // DAY_MS * DAY_MS + 1, DAY_MS)}
    for name, ledger in ledgers.items():
        for row in ledger:
            if row['allocation_status'] == 'CLOSED':
                day = row['close_received_ms'] // DAY_MS * DAY_MS
                if day in blocks:
                    blocks[day][name + '_pnl_usdt'] += _settled_pnl(row)
                    blocks[day][name + '_settlements'] += 1
    return list(blocks.values())


class _CurveSummary:
    """Accumulate the same peaks and drawdown while retaining just the final mark."""

    def __init__(self, initial, *, fingerprint=False):
        self.peak, self.drawdown = initial, 0.0
        self.margin = self.risk = 0
        self.last = None
        self.missing = False
        self.hash = hashlib.sha256() if fingerprint else None
        self.count = 0

    def append(self, point):
        self.count += 1
        self.last = point
        equity = point['equity_usdt']
        if equity is not None:
            self.peak = max(self.peak, equity)
            self.drawdown = max(self.drawdown, (self.peak - equity) / self.peak * 100)
        else:
            self.missing = True
        margin, risk = point['reserved_margin_usdt'], point['total_open_risk_usdt']
        self.margin = max(self.margin, margin) if self.count > 1 else margin
        self.risk = max(self.risk, risk) if self.count > 1 else risk
        if self.hash is not None:
            self.hash.update((_encoded(point) + '\n').encode())

    def receipt(self):
        return dict(points=self.count, sha256=self.hash.hexdigest(), final=self.last,
                    peak_equity_usdt=self.peak, missing_marks=self.missing)


def _metrics(ledger, virtual, curve, events, initial):
    funded = [row for row in ledger if row['allocation_status'] in ('OPEN', 'CLOSED')]
    closed = [row for row in funded if row['allocation_status'] == 'CLOSED']
    pnl = [_settled_pnl(row) for row in closed]
    positive, negative = sum(max(0, value) for value in pnl), -sum(min(0, value) for value in pnl)
    filled = [row for row in virtual if row['fill_time_ms'] is not None]
    if not isinstance(curve, _CurveSummary):
        summary = _CurveSummary(initial)
        for point in curve:
            summary.append(point)
        curve = summary
    blocks = _daily_blocks(events, {'baseline': ledger})
    daily = sorted(block['baseline_pnl_usdt'] / initial * 100 for block in blocks)
    tail = daily[:max(1, math.ceil(len(daily) * .05))]
    equity = curve.last['equity_usdt'] if curve.count else initial
    return {'initial_capital_usdt': initial, 'net_pnl_usdt': sum(pnl),
            'closed_net_pnl_known_at_close_usdt': sum(row['net_pnl_usdt'] for row in closed),
            'closed_positions_adjusted_after_close': sum(bool(row.get('adjusted_after_close')) for row in closed),
            'return_pct': sum(pnl) / initial * 100, 'equity_usdt': equity,
            'equity_return_pct': (equity / initial - 1) * 100 if equity is not None else None,
            'max_drawdown_pct': curve.drawdown if curve.count and not curve.missing else None,
            'cvar_95_pct': max(0, -sum(tail) / len(tail)) if len(daily) >= 20 else None,
            'profit_factor': positive / negative if negative else None,
            'expectancy_usdt': sum(pnl) / len(pnl) if pnl else None,
            'registered_setups': len(virtual), 'virtual_fills': len(filled),
            'funded_fills': len(funded), 'closed_positions': len(closed),
            'open_positions': len(funded) - len(closed),
            'fill_rate': len(filled) / len(virtual) if virtual else None,
            'allocation_rate': len(funded) / len(filled) if filled else None,
            'partial_at_entry_net_losses': sum(r['tracker_status'] == 'BREAKEVEN_AFTER_PARTIAL'
                                                and _settled_pnl(r) < 0 for r in closed),
            'observation_days': (events[-1]['received_ms'] - events[0]['received_ms']) / DAY_MS if events else 0,
            'net_cost_usdt': sum(row['cost_usdt'] for row in closed),
            'turnover_usdt': sum(row['notional_usdt'] for row in funded) + sum(_exit_turnover(row) for row in closed),
            'margin_peak_usdt': curve.margin,
            'risk_peak_usdt': curve.risk,
            'signal_to_fill_ms': _percentiles([row['fill_received_ms'] - row['signal_time_ms'] for row in funded])}


def _run(events, directory, configs, branch, missing, contract, extra_bps, latency_ms, depth_multiplier,
         *, compact=False):
    # R8 sqlite-reuse-v1: the replay is single-threaded on its own new database, so its
    # store keeps connections between transactions. Closed on every exit, errors included,
    # so the branch directory can be removed (Windows keeps open files locked).
    store = LearningStore(str(directory / 'ledger.db'), reuse_connections=True)
    try:
        return _run_branch(store, events, directory, configs, branch, missing, contract,
                           extra_bps, latency_ms, depth_multiplier, compact=compact)
    finally:
        store.close()


def _run_branch(store, events, directory, configs, branch, missing, contract, extra_bps, latency_ms,
                depth_multiplier, *, compact=False):
    costs = replace(configs['learning'], database_path=str(directory / 'ledger.db'),
                    slippage_bps_per_side=configs['learning'].slippage_bps_per_side + extra_bps / 2)
    tracker = PaperTradeTracker(store, configs['tracker'], configs['policy'], costs, configs['portfolio'])
    first = events[0]['received_ms'] if events else contract['as_of_ms']
    with store._connect() as conn:
        conn.execute('UPDATE paper_accounts SET started_at_ms=? WHERE account_id=?',
                     (first, tracker.portfolio.account_id))
    labels, fill_received, close_received, latest = {}, {}, {}, {}
    rejections = Counter()
    curve = _CurveSummary(configs['portfolio'].initial_balance_usdt, fingerprint=True) if compact else []
    accounting = opportunity_accounting.Tracker()
    # opportunity-ranking-v1: a branch may hold admitted setups for a window
    # and take only the best ones; held setups register when the batch closes.
    ranking = opportunity_ranking.Batcher(branch) if opportunity_ranking.active(branch) else None
    next_close = branch.get('entry_filter') == 'next_1m_break'
    last_bar, waiting = {}, {}

    def rejected_confirmation(key, event, reason):
        rejections[reason] += 1
        accounting.note(key, event, stage='filtered', reason=reason)

    order_latency = contract.get('order_latency_ms', 0)
    if extra_bps:
        order_latency += contract.get('stress', {}).get('order_latency_ms', 0)

    def register(key, event, setup):
        result = register_replay_setup(tracker, setup, order_latency_ms=order_latency,
                                       exit_rule=branch.get('exit_rule'))
        accounting.note_registration(key, event, result)
        for name in ('invalid', 'duplicate', 'blocked_active'):
            rejections[name] += result.get(name, 0)
        for row in result.get('new_setups', []):
            labels[row['paper_trade_id']] = {'method': event.get('method'), 'regime': setup.get('regime')}

    def flush():
        close, taken, left = ranking.decide()
        for key, event, _, position in left:
            rejections['ranked_out_by_policy'] += 1
            accounting.note(key, event, stage='ranked_out_by_policy', reason='rank_' + str(position))
        for key, event, setup, _ in taken:
            register(key, event, {**setup, 'received_ms': close})

    # No settlement can be certified until every source in this receipt
    # has been checked. Never inspect a mark from a later receipt.
    funding_groups = {}
    for item in events:
        if item["kind"] == "funding":
            funding_groups.setdefault(item["received_ms"], []).append(item)
    for index, event in enumerate(events):
        clock = event['received_ms'] + latency_ms
        kind = event['kind']
        if ranking is not None and ranking.due(event['received_ms']):
            flush()
        if kind in ('setup', 'opportunity'):
            key = opportunity_accounting.opportunity_key(event, index)
            if kind == 'opportunity' and event.get('status') != 'accepted':
                rejections['captured_' + str(event.get('status', 'missing_status'))] += 1
                setup = None
                reason = 'captured_non_entry_opportunity'
                accounting.note(key, event, stage='captured_non_entry',
                                reason=str(event.get('status', 'missing_status')))
            else:
                reason = _admit(event, branch)
                setup = _setup(event, branch, depth_multiplier)
                if reason:
                    accounting.note(key, event, stage='filtered', reason=reason)
                elif setup is None:
                    accounting.note(key, event, stage='missing_geometry', reason='missing_captured_geometry')
            if reason or setup is None:
                rejections[reason or 'missing_captured_geometry'] += 1
            elif next_close:
                identity = replay_policy.minute_key(event)
                trigger = last_bar.get(identity)
                close_ms = event.get('candle_close_ms', {}).get('1m')
                if (event.get('method') != 'scalp_rsi' or not trigger
                        or trigger['event_ms'] + 60_000 != close_ms
                        or close_ms > event.get('data_as_of_ms', -1)):
                    rejected_confirmation(key, event, 'missing_trigger_bar')
                elif identity in waiting:
                    rejected_confirmation(key, event, 'duplicate_trigger')
                else:
                    waiting[identity] = (key, event, setup, trigger)
            elif ranking is not None:
                ranking.add(index, key, event, setup)
            else:
                register(key, event, setup)
        elif kind == 'bar':
            _feed_context(store, event)
            if next_close and event['timeframe'] == '1m':
                identity = replay_policy.minute_key(event)
                if event['event_ms'] <= last_bar.get(identity, {}).get('event_ms', -1):
                    raise ValueError('Confirmation bars must be strictly increasing')
                last_bar[identity] = event
                if identity in waiting:
                    key, signal, setup, trigger = waiting.pop(identity)
                    if (event['event_ms'] != trigger['event_ms'] + 60_000
                            or event['received_ms'] >= event['event_ms'] + 120_000):
                        rejected_confirmation(key, signal, 'missing_confirmation_bar')
                    elif replay_policy.confirms(trigger, event, setup['plan']['side']):
                        register(key, signal, {**setup, 'received_ms': event['received_ms']})
                    else:
                        rejected_confirmation(key, signal, 'no_confirmation')
        elif kind == 'funding':
            group = funding_groups.pop(event['received_ms'], ())
            if group:
                for observation in sorted(group, key=_hash):
                    _feed_context(store, observation)
                tracker.portfolio.sync(observe_at_ms=clock)
        elif kind == 'quote':
            quote = dict(event)
            for key in ('bid_qty', 'ask_qty'):
                if quote.get(key) is not None:
                    quote[key] *= depth_multiplier
            # Same wire validation and monotone contract cursor as the worker.
            acceptance = replace(configs['execution'], quote_max_age_ms=max(
                configs['execution'].quote_max_age_ms, configs['execution'].exit_quote_max_age_ms))
            quote = executable_quote(quote, clock, acceptance)
            venue = event.get('exchange', 'binance')
            symbol = _canonical_symbol(event['symbol'])
            key = ('binance' if venue == 'binanceusdm' else venue, symbol)
            previous = latest.get(key)
            if quote is None or (previous and (quote['event_ms'] < previous['event_ms']
                                               or quote['update_id'] <= previous['update_id'])):
                rejections['invalid_or_out_of_order_quote'] += 1
            else:
                latest[key] = quote
                result = update_with_live_prices(tracker, {symbol: quote}, now_ms=clock,
                                                 execution_config=configs['execution'], replay_policy=branch)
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
                      # capital-efficiency-v1: tiền còn dùng được và rủi ro theo chiều.
                      'free_balance_usdt': state['free_balance_usdt'],
                      'exit_cost_reserve_usdt': state['open_exit_cost_reserve_usdt'],
                      'long_open_risk_usdt': state['long_open_risk_usdt'],
                      'short_open_risk_usdt': state['short_open_risk_usdt'],
                      'missing_marks': state['missing_marks']})
    while ranking is not None and ranking.held:
        flush()
    for key, event, _, _ in waiting.values():
        rejected_confirmation(key, event, 'missing_confirmation_bar')
    ledger, virtual = _ledger(tracker, labels, fill_received, close_received)
    with store._connect() as conn:
        ledger = _settled_results(conn, tracker.portfolio.account_id, ledger)
    for row in ledger:
        if row['allocation_status'] not in ('OPEN', 'CLOSED'):
            rejections[row['allocation_status']] += 1
    metrics = _metrics(ledger, virtual, curve, events, configs['portfolio'].initial_balance_usdt)
    # opportunity-accounting-v1: one final state per opportunity, money checked
    # against this branch's own event ledger.
    opportunities = opportunity_accounting.finalize(accounting, ledger, virtual)
    with store._connect() as conn:
        money = opportunity_accounting.reconcile_branch(conn, tracker.portfolio.account_id, ledger)
    funding = _funding_diagnostics(events, ledger, tracker.cost_model)
    blockers = []
    if contract['source'] == 'synthetic_fixture':
        blockers.append('synthetic_source')
    if missing:
        blockers.append('missing_capture_metadata')
    for reason in ('missing_confirmation_bar', 'missing_trigger_bar', 'missing_regime_snapshot'):
        if rejections[reason]:
            blockers.append(reason)
    if metrics['open_positions']:
        blockers.append('unsettled_funded_positions')
    pending = sum(row['exit_time_ms'] is None and row['terminal_at_ms'] is None for row in virtual)
    if pending:
        blockers.append('unmatured_virtual_outcomes')
    missing_marks = curve.missing if compact else any(point['missing_marks'] for point in curve)
    if missing_marks:
        blockers.append('missing_portfolio_marks')
    if rejections['missing_captured_geometry']:
        blockers.append('missing_captured_geometry')
    if metrics['funded_fills']:
        # funding-settlements-v1: lifted for this report only when every
        # funded position's funding came from exchange settlements.
        with store._connect() as conn:
            status = funding_settlement.summary(conn, tracker.portfolio.account_id)
            settled = set(status['settled_trade_ids'])
            funding['conflicted_trade_ids'] = status['conflicted_trade_ids']
        if funding['conflicted_trade_ids']:
            blockers.append('funding_source_conflict')
        funded = {row['paper_trade_id'] for row in ledger if row['allocation_status'] in ('OPEN', 'CLOSED')}
        if compact:
            funding['settled_trade_ids'] = sorted(funded & settled)
            funding['unverified_trade_ids'] = sorted(funded - settled)
        if not funded or not funded <= settled:
            blockers.append('runtime_funding_is_context_estimate')
    if funding['missing_positions']:
        blockers.append('missing_historical_funding_coverage')
    if not money['ok']:
        blockers.append('branch_money_does_not_match_ledger')
    if not opportunities['every_opportunity_has_one_state']:
        blockers.append('opportunity_without_final_state')
    return {'metrics': metrics, 'ledger': ledger, 'ledger_hash': _hash(ledger),
            **({'curve_summary': curve.receipt()} if compact else {'equity_curve': curve}),
            'virtual_outcomes': virtual,
            'funding_diagnostics': funding,
            'opportunity_accounting': opportunities, 'money_reconciliation': money,
            'selection_policy': ranking.summary() if ranking is not None else None,
            'rejections': dict(sorted((k, v) for k, v in rejections.items() if v)),
            'coverage': {'blocking_reasons': blockers, 'eligible_for_economic_evidence': not blockers,
                         'events': len(events), 'setup_events': sum(e['kind'] in ('setup', 'opportunity') for e in events),
                         'quote_events': sum(e['kind'] == 'quote' for e in events),
                         'missing_metadata': missing, 'source': contract['source'],
                         'open_positions': metrics['open_positions'], 'unmatured_virtual_outcomes': pending,
                         'funding_missing_positions': funding['missing_positions']},
            'semantics': {'order_latency_ms': order_latency, 'processing_latency_ms': latency_ms,
                          'funding': 'runtime_context_estimate', 'partial_margin_release': 'terminal_settlement',
                          'spread': 'executable_bid_ask_only', 'slippage': 'configured_model',
                          'cost_stress': 'extra_slippage_bps_per_side'}}


def _stress_parameters(contract):
    stress = contract.get('stress', {})
    latency = _integer(stress.get('latency_ms', 0), 'stress.latency_ms')
    depth = float(stress.get('depth_multiplier', 1.0))
    if not math.isfinite(depth) or not 0 < depth <= 1:
        raise ValueError('stress.depth_multiplier must be in (0, 1]')
    return latency, depth


def replay_portfolios(events, *, output_directory, baseline, candidate, contract, manifest=None):
    """Replay one locked feed into two new funded ledgers per registered scenario."""
    events, contract = copy.deepcopy(list(events)), copy.deepcopy(contract)
    baseline, candidate = copy.deepcopy(baseline), copy.deepcopy(candidate)
    configs = _configurations(contract)
    missing = _validate(events, contract, (baseline, candidate))
    hashes = _input_hashes(events, contract, baseline, candidate, manifest)
    stress = contract.get('stress', {})
    latency, depth = _stress_parameters(contract)
    path = Path(output_directory).resolve()
    if path.suffix.lower() in ('.db', '.sqlite', '.sqlite3'):
        raise ValueError('Output must be a new directory, never a database path')
    path.mkdir(parents=True, exist_ok=False)
    effective = effective_financial_configs(configs)
    report = {'version': VERSION, **hashes, 'config_hash': _hash(effective),
              'source': contract['source'], 'scope': contract.get('scope'), 'as_of_ms': contract['as_of_ms'],
              'effective_configs': effective, 'branch_policies': {'baseline': baseline, 'candidate': candidate},
              'branches': {}, 'stress': [], 'auto_promote': False, 'paper_only': True}
    report['cost_semantics'] = dict(COST_SEMANTICS)
    report['cost_hash'] = portfolio_cost_fingerprint(effective, report['cost_semantics'])
    for extra in (0, 6, 12):
        scenario = {}
        for name, branch in (('baseline', baseline), ('candidate', candidate)):
            directory = path / ('base' if extra == 0 else f'stress-{extra}') / name
            directory.mkdir(parents=True)
            scenario[name] = _run(events, directory, configs, branch, missing, contract, extra,
                                  latency if extra else 0, depth if extra else 1)
            identity = {'comparison_hash': report['comparison_hash'], 'branch': name,
                        'extra_roundtrip_bps': extra, 'branch_policy': branch}
            scenario[name]['ledger_provenance'] = {'isolated': True, 'branch_id': _hash(identity),
                'comparison_hash': report['comparison_hash'], 'branch': name,
                'extra_roundtrip_bps': extra, 'branch_policy_hash': _hash(branch)}
        comparison = opportunity_accounting.compare(scenario['baseline'], scenario['candidate'],
                                                    as_of_ms=contract['as_of_ms'])
        if extra == 0:
            report['branches'] = scenario
            report['branch_comparison'] = comparison
        else:
            report['stress'].append({'extra_roundtrip_bps': extra, 'latency_ms': latency,
                                     'depth_multiplier': depth, 'branches': scenario,
                                     'branch_comparison': comparison})
    report['selection_scope'] = opportunity_accounting.selection_scope(events)
    report['ranking_comparison'] = opportunity_ranking.policy_note(baseline, candidate)
    report['paired_blocks'] = _daily_blocks(events, {k: v['ledger'] for k, v in report['branches'].items()})
    blockers = sorted({reason for branch in report['branches'].values() for reason in branch['coverage']['blocking_reasons']})
    if not events:
        blockers.append('empty_cohort')
    if contract['source'] != 'synthetic_fixture' and manifest is None:
        blockers.append('unsealed_cohort')
    if contract['source'] != 'synthetic_fixture':
        locked = contract.get('configs', {})
        if any(not set(asdict(default)).issubset(locked.get(key, {})) for key, default in CONFIGS.items()):
            blockers.append('incomplete_locked_configuration')
    if engine_fingerprint() != report['engine_hash']:
        blockers.append('engine_changed_during_replay')
    if 'latency_ms' not in stress or 'depth_multiplier' not in stress:
        blockers.append('latency_or_depth_stress_not_registered')
    elif contract['source'] != 'synthetic_fixture' and (latency == 0 or depth == 1):
        blockers.append('latency_or_depth_stress_not_adverse')
    report['coverage'] = {'blocking_reasons': blockers, 'eligible_for_economic_evidence': not blockers,
                          'events': len(events), 'setup_events': sum(e['kind'] in ('setup', 'opportunity') for e in events),
                          'quote_events': sum(e['kind'] == 'quote' for e in events), 'missing_metadata': missing,
                          'source': contract['source']}
    report['report_hash'] = _hash(report)
    (path / 'report.json').write_text(_encoded(report), encoding='utf-8')
    return report

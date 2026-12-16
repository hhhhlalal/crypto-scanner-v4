"""Evidence-bound shadow routing and prospective capture, never exchange orders.

Gate verification happens during background preparation. Matching consumes a
prepared immutable snapshot and rechecks scope, age and persisted rollback state.
Paper allocation still belongs to the existing P8 sizing/lifecycle engine.
"""
from dataclasses import dataclass, field
import json
import math
import time
from collections import defaultdict
from itertools import pairwise

from config.router import ROUTER
from learning.execution.quotes import executable_quote
from learning.capture.market_producers import (
    BAR_MS, METHODS, PRODUCER_VERSION, digest, encode, engine_hash, number,
    observe_market, select_observation_symbols,
)
from learning.regime import effective_regime_version

VERSION = 'market-router-v1'
CAPTURE_VERSION = 'router-capture-v1'
_PREPARATION_TOKEN = object()
__all__ = ['EvidenceCells', 'RouterDecision', 'ShadowRecorder', 'observe_market',
           'select_observation_symbols', 'prepare_evidence_cells', 'route',
           'transition_diagnostics', 'verify_capture_receipt', 'validate_pilot_entry', 'summarize']


def _now(value=None):
    stamp = int(time.time() * 1000) if value is None else value
    if type(stamp) is not int or stamp <= 0:
        raise ValueError('A positive integer clock is required')
    return stamp


@dataclass(frozen=True)
class EvidenceCells:
    claims_json: str
    prepared_at_ms: int
    financial_binding_json: str = '{}'
    _preparation_token: object = field(default=None, repr=False, compare=False)

    def claims(self):
        return json.loads(self.claims_json)

    def financial_binding(self):
        return json.loads(self.financial_binding_json)


def prepare_evidence_cells(cells, *, registry=None, now_ms=None):
    """Recompute gates and current deployment binding outside the matching worker.

    Refresh after configuration changes. Matching uses this immutable, age-bounded
    snapshot and performs no file hashing, registry lookup or ledger inference.
    """
    from learning.research.economic_portfolio import FINANCIAL_HASH_FIELDS, current_financial_binding
    from learning.economics.evidence import verify_evidence_cell
    now = _now(now_ms)
    binding = {**current_financial_binding(), 'routing_engine_hash': engine_hash()}
    claims = []
    for cell in cells:
        result = verify_evidence_cell(cell, registry=registry, now_ms=now)
        changed = ['current_financial_' + key.removesuffix('_hash') + '_changed'
                   for key in FINANCIAL_HASH_FIELDS if result.get(key) != binding[key]]
        result = {**result, 'paper_ready': result.get('paper_ready') is True and not changed,
                  'blocking_reasons': sorted(set(result.get('blocking_reasons', []) + changed))}
        claims.append(result)
    return EvidenceCells(encode(claims), now, encode(binding), _PREPARATION_TOKEN)


@dataclass(frozen=True)
class RouterDecision:
    decision_id: str
    payload_json: str

    def to_dict(self):
        return {**json.loads(self.payload_json), 'decision_id': self.decision_id}

    @property
    def action(self):
        return json.loads(self.payload_json)['action']


def _candidate_reason(item, config, now, binding):
    if item.get('status') != 'accepted':
        return item.get('status') or 'missing_status'
    stamp = item.get('signal_time_ms')
    if type(stamp) is not int or not 0 <= now - stamp <= config.max_signal_age_ms:
        return 'stale_or_future_signal'
    if item.get('source') != 'public_market_observation':
        return 'unverified_market_source'
    if item.get('method') not in METHODS or item.get('side') not in ('LONG', 'SHORT'):
        return 'invalid_method_or_side'
    opportunity = digest([item.get('exchange'), item.get('symbol'), item.get('timeframe'), stamp])
    if item.get('opportunity_id') != opportunity or item.get('candidate_id') != digest([opportunity, item['method'], item['side']]):
        return 'invalid_opportunity_identity'
    if (item.get('producer_version') != PRODUCER_VERSION or item.get('engine_hash') != binding.get('routing_engine_hash')
            or item.get('config_hash') != config.fingerprint()):
        return 'engine_or_config_changed'
    regime = item.get('regime') or {}
    if regime.get('regime_quality') != 'COMPLETE' or regime.get('regime_version') != effective_regime_version():
        return 'missing_or_changed_regime'
    if regime.get('trend_regime') in ('UNKNOWN', 'TRANSITION') or regime.get('volatility_regime') == 'HIGH_VOL':
        return 'unsupported_transition_or_high_vol'
    close = item.get('history_last_close_ms')
    if type(close) is not int or not 0 <= stamp - close < BAR_MS:
        return 'missing_or_stale_history'
    plan = item.get('plan') or {}
    entry, stop, target = (number(plan.get(k)) for k in ('entry', 'stop_loss', 'take_profit'))
    if (entry is None or stop is None or target is None or min(entry, stop, target) <= 0
            or plan.get('side') != item['side'] or not (stop < entry < target if item['side'] == 'LONG' else target < entry < stop)):
        return 'invalid_geometry'
    return None


def _cell_matches(claim, item, now, binding):
    if claim.get('valid') is not True or claim.get('economic_evidence_passed') is not True or claim.get('paper_ready') is not True:
        return False
    if not claim.get('evidence_id') or not claim.get('contract_hash') or not claim.get('cost_hash'):
        return False
    if any(not binding.get(key) or claim.get(key) != binding[key]
           for key in ('engine_hash', 'config_hash', 'cost_hash')):
        return False
    scope = claim.get('scope')
    if not isinstance(scope, dict):
        return False
    expected = {key: item.get(key) for key in ('method', 'producer_version', 'regime_version', 'exchange', 'symbol', 'timeframe')}
    expected['regime'] = item['regime']['combined_regime']
    if any(scope.get(key) != value for key, value in expected.items()):
        return False
    if any(scope.get(key) != item.get(key) for key in ('routing_engine_hash', 'routing_config_hash')):
        return False
    validity = claim.get('validity_ms') or {}
    start, end = validity.get('start_ms'), validity.get('end_ms')
    if type(start) is not int or type(end) is not int or not start <= now < end:
        return False
    required = scope.get('required_telemetry', [])
    if not isinstance(required, list):
        return False
    for name in required:
        sample = item.get('flow') if name == 'flow' else item.get('crowd', {}).get(name)
        if not sample or sample.get('quality', {}).get('usable') is not True:
            return False
    return True


def route(opportunities, evidence_cells, config=ROUTER, now_ms=None):
    """Choose one evidence-qualified candidate or abstain, without allocations."""
    now = _now(now_ms)
    items, rejected, reason = {}, [], None
    for item in opportunities:
        candidate = item.get('candidate_id')
        if not isinstance(candidate, str) or not candidate:
            reason = 'invalid_candidate_identity'
            continue
        if candidate in items and encode(items[candidate]) != encode(item):
            reason = 'conflicting_duplicate'
        items[candidate] = item
    claims, binding = [], {}
    prepared = (isinstance(evidence_cells, EvidenceCells)
                and evidence_cells._preparation_token is _PREPARATION_TOKEN)
    if prepared:
        try:
            claims, binding = evidence_cells.claims(), evidence_cells.financial_binding()
            prepared = (isinstance(claims, list) and all(isinstance(claim, dict) for claim in claims)
                        and isinstance(binding, dict) and all(isinstance(binding.get(key), str) and binding[key]
                            for key in ('engine_hash', 'config_hash', 'cost_hash', 'routing_engine_hash')))
        except (TypeError, ValueError):
            prepared = False
    if not prepared:
        claims, binding = [], {}
    if not config.enabled or config.mode == 'disabled':
        reason = 'router_disabled'
    elif not prepared:
        reason = reason or 'evidence_not_prepared'
    elif not 0 <= now - evidence_cells.prepared_at_ms <= config.evidence_cache_max_age_ms:
        reason = reason or 'stale_evidence_cache'
    eligible, directions = [], defaultdict(set)
    for item in items.values():
        blocked = _candidate_reason(item, config, now, binding)
        if not blocked:
            directions[item['opportunity_id']].add(item['side'])
            matched = [c for c in claims if _cell_matches(c, item, now, binding)]
            if len(matched) == 1:
                eligible.append((item, matched[0]))
            else:
                blocked = 'missing_or_ambiguous_economic_forward_evidence'
        if blocked:
            rejected.append({'candidate_id': item.get('candidate_id'), 'reason': blocked})
    if any(len(sides) > 1 for sides in directions.values()):
        reason = reason or 'opposing_candidates'
    if len(eligible) > 1:
        reason = reason or 'ambiguous_candidates'
    selected, claim = eligible[0] if len(eligible) == 1 and not reason else (None, None)
    payload = {'version': VERSION, 'decision_time_ms': now, 'mode': config.mode,
               'action': 'SELECT' if selected else 'ABSTAIN',
               'reason': 'verified_method_regime' if selected else reason or 'no_eligible_evidence',
               'selected': selected, 'evidence_id': claim['evidence_id'] if claim else None,
               'contract_hash': claim['contract_hash'] if claim else None,
               'config_hash': config.fingerprint(), 'opportunity_hashes': {key: digest(item) for key, item in sorted(items.items())},
               'rejected': rejected, 'paper_only': True, 'capital_effect': False}
    return RouterDecision(digest(payload), encode(payload))


def transition_diagnostics(observations, *, as_of_ms, train_end_ms, states=None, smoothing=1.0, interval_ms=BAR_MS):
    """Past-only Markov diagnostics with a fixed temporal holdout, not win odds."""
    if (type(as_of_ms) is not int or type(train_end_ms) is not int or not 0 < train_end_ms < as_of_ms
            or number(smoothing) is None or smoothing <= 0 or type(interval_ms) is not int or interval_ms <= 0):
        raise ValueError('Invalid transition window or smoothing')
    allowed = tuple(states or ('TREND_UP', 'TREND_DOWN', 'RANGE', 'TRANSITION', 'HIGH_VOL'))
    if not allowed or len(set(allowed)) != len(allowed):
        raise ValueError('Unique transition states required')
    grouped, ignored = defaultdict(dict), 0
    for observation in observations:
        stamp = observation.get('event_time_ms')
        observed = observation.get('observed_at_ms')
        state = observation.get('market_regime')
        if (type(stamp) is not int or type(observed) is not int or not 0 < stamp <= observed <= as_of_ms
                or state not in allowed or observation.get('regime_version') != effective_regime_version()):
            ignored += 1
            continue
        key = (observation.get('exchange'), observation.get('symbol'), observation.get('timeframe'))
        if stamp in grouped[key] and grouped[key][stamp][0] != state:
            raise ValueError('Conflicting regime observation')
        previous = grouped[key].get(stamp)
        grouped[key][stamp] = (state, min(observed, previous[1]) if previous else observed)
    counts = {a: {b: 0 for b in allowed} for a in allowed}
    holdout = []
    for history in grouped.values():
        for (previous_ms, (previous, previous_observed)), (stamp, (state, observed)) in pairwise(sorted(history.items())):
            if stamp - previous_ms != interval_ms:
                ignored += 1
            elif stamp <= train_end_ms:
                if max(previous_observed, observed) <= train_end_ms:
                    counts[previous][state] += 1
                else:
                    ignored += 1
            elif previous_observed <= stamp:
                holdout.append((previous, state))
            else:
                ignored += 1
    probabilities, uncertainty = {}, {}
    for state, row in counts.items():
        total = sum(row.values())
        concentration = total + smoothing * len(allowed)
        probabilities[state] = {next_state: (count + smoothing) / concentration for next_state, count in row.items()}
        uncertainty[state] = {'observed_transitions': total, 'prior_only': total == 0,
                              'entropy': -sum(p * math.log(p) for p in probabilities[state].values()),
                              'standard_error': {b: math.sqrt(p * (1 - p) / (concentration + 1)) for b, p in probabilities[state].items()}}
    return {'version': 'regime-transition-diagnostics-v1', 'regime_version': effective_regime_version(),
            'train_end_ms': train_end_ms, 'as_of_ms': as_of_ms, 'smoothing': smoothing,
            'probabilities': probabilities, 'uncertainty': uncertainty, 'training_counts': counts,
            'holdout_count': len(holdout), 'holdout_log_loss': -sum(math.log(probabilities[a][b]) for a, b in holdout) / len(holdout) if holdout else None,
            'ignored_observations_or_gaps': ignored, 'diagnostic_only': True, 'price_or_win_probability': False}


class ShadowRecorder:
    """Append-only, replayable capture; never writes allocation/position tables."""
    def __init__(self, store, config=ROUTER, *, clock=None):
        self.store, self.config = store, config
        self.clock = clock or (lambda: int(time.time() * 1000))
        with store._connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS market_router_opportunities (
                    candidate_id TEXT PRIMARY KEY, signal_time_ms INTEGER NOT NULL,
                    captured_at_ms INTEGER NOT NULL, payload_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS market_router_decisions (
                    decision_id TEXT PRIMARY KEY, decision_time_ms INTEGER NOT NULL,
                    captured_at_ms INTEGER NOT NULL, source TEXT NOT NULL, payload_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS market_router_links (
                    decision_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                    PRIMARY KEY(decision_id,candidate_id));
                CREATE TABLE IF NOT EXISTS market_router_state (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload_json TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS ix_router_capture_window ON market_router_decisions(decision_time_ms);
                CREATE TRIGGER IF NOT EXISTS router_opportunity_no_update BEFORE UPDATE ON market_router_opportunities
                    BEGIN SELECT RAISE(ABORT,'router observations are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS router_opportunity_no_delete BEFORE DELETE ON market_router_opportunities
                    BEGIN SELECT RAISE(ABORT,'router observations are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS router_decision_no_update BEFORE UPDATE ON market_router_decisions
                    BEGIN SELECT RAISE(ABORT,'router decisions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS router_decision_no_delete BEFORE DELETE ON market_router_decisions
                    BEGIN SELECT RAISE(ABORT,'router decisions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS router_links_no_update BEFORE UPDATE ON market_router_links
                    BEGIN SELECT RAISE(ABORT,'router links are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS router_links_no_delete BEFORE DELETE ON market_router_links
                    BEGIN SELECT RAISE(ABORT,'router links are immutable'); END;
            ''')

    def capture(self, opportunities, decision, *, source='prospective_capture', now_ms=None):
        now = _now(self.clock())
        if now_ms is not None and abs(_now(now_ms) - now) > 1_000:
            raise ValueError('Capture clock cannot be backdated')
        data = decision.to_dict()
        if digest(json.loads(decision.payload_json)) != decision.decision_id or source != 'prospective_capture':
            raise ValueError('Invalid decision identity or prospective source')
        items = {r['candidate_id']: r for r in opportunities}
        if len(items) != len(opportunities) or data['opportunity_hashes'] != {k: digest(v) for k, v in items.items()}:
            raise ValueError('Capture must include every decision observation exactly once')
        groups = defaultdict(set)
        for item in items.values():
            groups[item['opportunity_id']].add((item['method'], item['side']))
        if not groups or any(pairs != {(method, side) for method in METHODS for side in ('LONG', 'SHORT')} for pairs in groups.values()):
            raise ValueError('Capture must retain all method/side opportunities')
        if not 0 <= now - data['decision_time_ms'] <= self.config.capture_max_delay_ms:
            raise ValueError('Late or future decision capture')
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute('SELECT payload_json FROM market_router_decisions WHERE decision_id=?', (decision.decision_id,)).fetchone()
            if existing:
                if existing[0] != decision.payload_json:
                    raise ValueError('Conflicting decision capture')
                return {'decision_id': decision.decision_id, 'duplicate': True, 'captured': 0}
            has_paper = conn.execute("SELECT 1 FROM sqlite_master WHERE name='paper_trades'").fetchone()
            for candidate, item in items.items():
                opportunity = digest([item['exchange'], item['symbol'], item['timeframe'], item['signal_time_ms']])
                if (item.get('source') != 'public_market_observation' or item['opportunity_id'] != opportunity
                        or candidate != digest([opportunity, item['method'], item['side']])
                        or item.get('engine_hash') != engine_hash()
                        or item.get('config_hash') != self.config.fingerprint()
                        or data['config_hash'] != self.config.fingerprint()):
                    raise ValueError('Capture source, identity or version mismatch')
                if not 0 <= now - item['signal_time_ms'] <= self.config.capture_max_delay_ms:
                    raise ValueError('Capture cannot backfill stale or future opportunities')
                if any(item.get(key) is not None for key in ('outcome', 'outcome_time_ms', 'exit_time_ms', 'net_r')):
                    raise ValueError('Outcome must not be known at capture')
                if has_paper and conn.execute('''SELECT 1 FROM paper_trades WHERE exchange IN (?,?)
                        AND UPPER(substr(symbol,1,instr(symbol||':',':')-1))=? AND signal_time_ms=?
                        AND ((fill_time_ms IS NOT NULL AND fill_time_ms<=?)
                             OR (exit_time_ms IS NOT NULL AND exit_time_ms<=?)) LIMIT 1''',
                        (item['exchange'], 'binanceusdm' if item['exchange'] == 'binance' else item['exchange'],
                         item['symbol'], item['signal_time_ms'], now, now)).fetchone():
                    raise ValueError('Paper execution or outcome already exists')
                previous = conn.execute('SELECT payload_json FROM market_router_opportunities WHERE candidate_id=?', (candidate,)).fetchone()
                payload = encode(item)
                if previous and previous[0] != payload:
                    raise ValueError('Conflicting prospective opportunity')
                conn.execute('INSERT OR IGNORE INTO market_router_opportunities VALUES (?,?,?,?)',
                             (candidate, item['signal_time_ms'], now, payload))
            conn.execute('INSERT INTO market_router_decisions VALUES (?,?,?,?,?)',
                         (decision.decision_id, data['decision_time_ms'], now, source, decision.payload_json))
            conn.executemany('INSERT INTO market_router_links VALUES (?,?)', [(decision.decision_id, k) for k in items])
        return {'decision_id': decision.decision_id, 'duplicate': False, 'captured': len(items),
                'payload_hash': digest(data), 'captured_at_ms': now}

    def read(self, decision_id):
        with self.store._connect() as conn:
            row = conn.execute('SELECT payload_json,captured_at_ms FROM market_router_decisions WHERE decision_id=?', (decision_id,)).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        if digest(data) != decision_id:
            raise ValueError('Corrupt persisted router decision')
        return {**data, 'decision_id': decision_id, 'captured_at_ms': row[1]}

    def summarize(self):
        return summarize(self.store)

    def receipt(self, start_ms, end_ms, *, expected_decisions=None, expected_opportunities=None, now_ms=None):
        now = _now(self.clock() if now_ms is None else now_ms)
        if type(start_ms) is not int or type(end_ms) is not int or not 0 < start_ms < end_ms:
            raise ValueError('Invalid capture window')
        for value in (expected_decisions, expected_opportunities):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError('Invalid expected capture count')
        with self.store._connect() as conn:
            rows = conn.execute('''SELECT d.decision_id,d.decision_time_ms,d.captured_at_ms,d.source,d.payload_json,
                    o.candidate_id,o.signal_time_ms,o.captured_at_ms,o.payload_json
                FROM market_router_decisions d JOIN market_router_links l USING(decision_id)
                JOIN market_router_opportunities o USING(candidate_id)
                WHERE d.decision_time_ms>=? AND d.decision_time_ms<? ORDER BY d.decision_id,o.candidate_id''', (start_ms, end_ms)).fetchall()
        decisions = {r[0] for r in rows}
        opportunities = {r[5] for r in rows}
        missing = None if expected_decisions is None or expected_opportunities is None else (
            abs(expected_decisions - len(decisions)) + abs(expected_opportunities - len(opportunities)))
        late = sum(not 0 <= r[7] - r[6] <= self.config.capture_max_delay_ms or not start_ms <= r[6] < end_ms for r in rows)
        configs = {json.loads(r[4])['config_hash'] for r in rows}
        valid_source = all(r[3] == 'prospective_capture' for r in rows)
        complete = bool(decisions) and missing == 0 and late == 0 and now >= end_ms and len(configs) == 1 and valid_source
        proof = {'version': CAPTURE_VERSION, 'source': 'prospective_capture', 'start_ms': start_ms, 'end_ms': end_ms,
                 'decision_count': len(decisions), 'opportunity_count': len(opportunities),
                 'expected_decisions': expected_decisions, 'expected_opportunities': expected_opportunities,
                 'missing_capture': missing, 'late_capture': late,
                 'event_window_bounds': {'min_ms': min((r[6] for r in rows), default=None), 'max_ms': max((r[6] for r in rows), default=None)},
                 'status': 'complete' if complete else 'insufficient_capture',
                 'config_hash': next(iter(configs)) if len(configs) == 1 else None,
                 'payload_hash': digest([list(row) for row in rows])}
        return {**proof, 'receipt_hash': digest(proof)}

    def status(self):
        with self.store._connect() as conn:
            row = conn.execute('SELECT payload_json FROM market_router_state WHERE singleton=1').fetchone()
        return json.loads(row[0]) if row else {'halted': False, 'reason': None}

    def stop(self, reason, *, now_ms=None):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('Rollback reason required')
        state = {'halted': True, 'reason': reason, 'stopped_at_ms': _now(now_ms),
                 'positions_preserved': True, 'ledger_preserved': True, 'fresh_quote_exits_preserved': True}
        with self.store._connect() as conn:
            conn.execute('INSERT OR REPLACE INTO market_router_state VALUES (1,?)', (encode(state),))
        return state

    def monitor(self, metrics, *, now_ms=None):
        """Locked operational rollback thresholds; missing metrics stay missing."""
        checks = [('missing_fraction', self.config.max_missing_fraction),
                  ('latency_p95_ms', self.config.max_latency_p95_ms),
                  ('drawdown_pct', self.config.max_pilot_drawdown_pct)]
        missing = [key for key, _ in checks if number(metrics.get(key)) is None]
        reasons = [key for key, cap in checks if number(metrics.get(key)) is not None and number(metrics[key]) > cap]
        if metrics.get('stale_feed') is True:
            reasons.append('stale_feed')
        fills = number(metrics.get('mature_fills'))
        utility = number(metrics.get('net_utility_usdt'))
        if fills is not None and fills >= self.config.monitor_min_fills and utility is not None and utility < 0:
            reasons.append('negative_mature_utility')
        if reasons:
            self.stop(','.join(reasons), now_ms=now_ms)
        return {'state': self.status(), 'missing_metrics': missing, 'blocking_reasons': reasons,
                'monitoring_ready': not missing, 'capital_effect': False}


def verify_capture_receipt(receipt, *, recorder=None, now_ms=None):
    if recorder is None:
        return {'valid': False, 'blocking_reasons': ['trusted_capture_recorder_required']}
    try:
        actual = recorder.receipt(receipt['start_ms'], receipt['end_ms'],
                                  expected_decisions=receipt['expected_decisions'],
                                  expected_opportunities=receipt['expected_opportunities'], now_ms=now_ms)
        valid = actual == receipt and actual['status'] == 'complete'
    except (KeyError, TypeError, ValueError):
        valid = False
    return {'valid': valid, 'blocking_reasons': [] if valid else ['capture_receipt_mismatch_or_incomplete']}


def summarize(store):
    """Read saved router status without initializing schema or producing decisions."""
    with store._connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='market_router_decisions'").fetchone():
            return {'version': VERSION, 'status': 'not_started', 'decision_count': 0,
                    'opportunity_count': 0, 'latest': None, 'state': None, 'capital_effect': False}
        count = conn.execute('SELECT COUNT(*) FROM market_router_decisions').fetchone()[0]
        opportunities = conn.execute('SELECT COUNT(*) FROM market_router_opportunities').fetchone()[0]
        latest = conn.execute('SELECT decision_id,payload_json,captured_at_ms FROM market_router_decisions ORDER BY decision_time_ms DESC LIMIT 1').fetchone()
        state = conn.execute('SELECT payload_json FROM market_router_state WHERE singleton=1').fetchone()
    data = json.loads(latest[1]) if latest else None
    return {'version': VERSION, 'status': 'observing' if latest else 'no_capture',
            'decision_count': count, 'opportunity_count': opportunities,
            'latest': {'decision_id': latest[0], 'captured_at_ms': latest[2], 'action': data['action'],
                       'reason': data['reason'], 'evidence_id': data['evidence_id']} if latest else None,
            'state': json.loads(state[0]) if state else {'halted': False, 'reason': None},
            'paper_only': True, 'capital_effect': False}


def validate_pilot_entry(decision_id, evidence_cells, *, recorder, quote, now_ms, config=ROUTER,
                         account_risk_cap_pct=None, current_max_leverage=None, existing_position=False, for_exit=False):
    """Authorization only; callers must still apply every P8 allocation gate."""
    now = _now(now_ms)
    if executable_quote(quote, now, for_exit=for_exit) is None:
        return False, 'stale_or_invalid_quote'
    data = recorder.read(decision_id)
    if not data or data['action'] != 'SELECT' or not data.get('selected'):
        return False, 'missing_prospective_pilot_decision'
    selected = data['selected']
    if quote.get('exchange') not in (selected['exchange'], 'binanceusdm' if selected['exchange'] == 'binance' else selected['exchange']):
        return False, 'quote_exchange_mismatch'
    from market.live_prices import contract_id
    quote_contract = quote.get('contract') or contract_id(selected['exchange'], quote.get('symbol', ''))
    if quote_contract != contract_id(selected['exchange'], selected['symbol']):
        return False, 'quote_contract_mismatch'
    if for_exit:
        return True, 'fresh_quote_exit_independent_of_router'
    if not config.enabled or config.mode != 'paper':
        return False, 'paper_pilot_disabled'
    if recorder.status()['halted']:
        return False, 'router_rolled_back'
    if existing_position:
        return False, 'existing_position'
    if data['mode'] != 'paper':
        return False, 'missing_prospective_pilot_decision'
    if data['config_hash'] != config.fingerprint():
        return False, 'pilot_config_changed'
    if (not config.pilot_contract_hash or data['contract_hash'] != config.pilot_contract_hash
            or selected['symbol'] not in config.pilot_symbols or selected['method'] not in config.pilot_methods
            or selected['regime']['combined_regime'] not in config.pilot_regimes):
        return False, 'outside_locked_pilot_scope'
    risk, leverage = number(account_risk_cap_pct), number(current_max_leverage)
    if risk is None or leverage is None or not 0 < config.max_risk_per_trade_pct <= min(1, risk) or not 1 <= config.max_leverage <= leverage:
        return False, 'pilot_exceeds_current_p8_limits'
    observed_cap = number(selected.get('context', {}).get('max_leverage_at_signal'))
    if observed_cap is None or config.max_leverage > observed_cap:
        return False, 'pilot_exceeds_observed_leverage_cap'
    if int(quote['event_ms']) < max(data['decision_time_ms'], data['captured_at_ms']):
        return False, 'quote_predates_prospective_decision'
    current = route([selected], evidence_cells, config, now)
    if current.action != 'SELECT' or current.to_dict()['evidence_id'] != data['evidence_id']:
        return False, 'current_economic_forward_gate_failed'
    return True, 'authorized_paper_only_p8_gates_still_required'

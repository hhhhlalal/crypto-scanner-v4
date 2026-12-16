"""Causal producers, gate-bound routing and isolated prospective capture."""
import copy
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from config.router import RouterConfig
from learning.capture.market_producers import (
    BAR_MS,
    METHODS,
    observe_market,
    select_observation_symbols,
    telemetry_quality,
)
from learning.regime import classify_regime
from learning.capture.market_router import (
    EvidenceCells, ShadowRecorder, prepare_evidence_cells, route, transition_diagnostics,
    validate_pilot_entry, verify_capture_receipt,
)
from learning.capture.market_producers import encode
from learning.research.economic_portfolio import current_financial_binding

SIGNAL_MS = 1_800_000_000_000


def market():
    index = pd.to_datetime([SIGNAL_MS - (32 - i) * BAR_MS for i in range(32)], unit='ms', utc=True)
    frame = pd.DataFrame({'open': [100.0] * 32, 'high': [100.2] * 32,
                          'low': [99.8] * 32, 'close': [100.0] * 32,
                          'volume': [100.0] * 32}, index=index)
    frame.iloc[-1] = [99.95, 100.2, 99.7, 100.1, 100]
    bundle = SimpleNamespace(ohlcv={'5m': frame}, max_leverage=10, execution_rules={})
    hour = SimpleNamespace(event_time_ms=SIGNAL_MS - 3_600_000, adx=10, bb_bandwidth_pctile=50)
    ta = SimpleNamespace(as_of_ms=SIGNAL_MS, per_tf={'1h': hour}, trend_score=50)
    return bundle, ta


def test_range_opportunity_is_observed_without_trend_tide():
    bundle, ta = market()
    observations = observe_market('btc/usdt:usdt', bundle, ta, SIGNAL_MS)
    assert len(observations) == 6
    assert {r['method'] for r in observations} == set(METHODS)
    assert len({r['candidate_id'] for r in observations}) == 6
    assert len({r['opportunity_id'] for r in observations}) == 1
    sweep = next(r for r in observations if r['method'] == 'sweep_reclaim' and r['side'] == 'LONG')
    assert sweep['status'] == 'accepted'
    assert sweep['symbol'] == 'BTC/USDT'
    assert sweep['regime'] == classify_regime(
        {'trend_score': 50, 'adx_1h': 10, 'bb_bandwidth_pctile_1h': 50}, side='LONG').to_dict()
    assert sweep['plan']['stop_loss'] < sweep['plan']['entry'] < sweep['plan']['take_profit']
    assert all(r['status'] == 'missing_flow' for r in observations if r['method'] == 'order_flow')


def test_future_candles_do_not_change_frozen_observation():
    bundle, ta = market()
    original = observe_market('BTC/USDT', bundle, ta, SIGNAL_MS)
    future = pd.DataFrame({'open': [100.0], 'high': [200.0], 'low': [90.0], 'close': [150.0], 'volume': [1000.0]},
                          index=pd.to_datetime([SIGNAL_MS], unit='ms', utc=True))
    bundle.ohlcv['5m'] = pd.concat([bundle.ohlcv['5m'], future])
    assert observe_market('BTC/USDT', bundle, ta, SIGNAL_MS) == original


def test_missing_history_and_future_ta_do_not_invent_regime():
    bundle, ta = market()
    bundle.ohlcv['5m'] = bundle.ohlcv['5m'].iloc[::2]
    ta.as_of_ms = SIGNAL_MS + 1
    observations = observe_market('BTC/USDT', bundle, ta, SIGNAL_MS)
    assert all(r['status'] == 'missing_history' and r['plan'] is None for r in observations)
    assert all(r['regime']['regime_quality'] == 'UNKNOWN' for r in observations)


@pytest.mark.parametrize('source,observed', [
    (SIGNAL_MS + 1, SIGNAL_MS + 1),
    (SIGNAL_MS - 1, SIGNAL_MS + 1),
    (SIGNAL_MS - BAR_MS - 1, SIGNAL_MS - 1),
])
def test_flow_timestamp_or_ttl_failure_remains_missing(source, observed):
    bundle, ta = market()
    flow = {'source': 'exchange_taker', 'window_end_ms': source,
            'observed_at_ms': observed, 'imbalance': .8}
    result = observe_market('BTC/USDT', bundle, ta, SIGNAL_MS, flow=flow)
    assert all(r['status'] == 'missing_flow' for r in result if r['method'] == 'order_flow')


def test_telemetry_receipt_does_not_renew_source_age():
    assert not telemetry_quality({'source': 'funding', 'source_time_ms': SIGNAL_MS - BAR_MS - 1,
                                  'observed_at_ms': SIGNAL_MS}, SIGNAL_MS, BAR_MS)['usable']
    assert telemetry_quality({'source': 'funding', 'source_time_ms': SIGNAL_MS - BAR_MS,
                               'observed_at_ms': SIGNAL_MS}, SIGNAL_MS, BAR_MS)['usable']


def test_shortlist_includes_range_and_config_can_remain_inert():
    config = RouterConfig(enabled=False, mode='shadow')
    assert not config.enabled and config.mode == 'shadow'
    bundle, ta = market()
    assert select_observation_symbols({'RANGE/USDT': ta}, {'RANGE/USDT': bundle}, limit=1) == ['RANGE/USDT']
    with pytest.raises(ValueError, match='P8'):
        replace(config, max_risk_per_trade_pct=1.01)
    with pytest.raises(ValueError, match='mode'):
        replace(config, mode='live')


def routing_fixture(*, mode='paper'):
    bundle, ta = market()
    config = RouterConfig(enabled=True, mode=mode, pilot_symbols=('BTC/USDT',),
                          pilot_methods=('sweep_reclaim',), pilot_regimes=('RANGE__NORMAL_VOL',),
                          pilot_contract_hash='locked-contract')
    opportunities = observe_market('BTC/USDT', bundle, ta, SIGNAL_MS, config=config)
    selected = next(r for r in opportunities if r['status'] == 'accepted')
    scope = {k: selected[k] for k in ('method', 'producer_version', 'regime_version', 'exchange', 'symbol', 'timeframe')}
    scope['regime'] = selected['regime']['combined_regime']
    scope['routing_engine_hash'] = selected['routing_engine_hash']
    scope['routing_config_hash'] = selected['routing_config_hash']
    # A verifier-result fixture; raw callers' flags are tested separately below.
    claim = {'valid': True, 'economic_evidence_passed': True, 'paper_ready': True,
             'evidence_id': 'sealed-forward', 'contract_hash': 'locked-contract',
             'scope': scope, **current_financial_binding(),
             'validity_ms': {'start_ms': SIGNAL_MS - 1, 'end_ms': SIGNAL_MS + 1_000_000}}
    prepared = prepared_claim(claim)
    return config, opportunities, selected, claim, prepared


def prepared_claim(claim):
    # This stub stands for a recomputed sealed historical + persisted forward cell.
    with patch('learning.economics.evidence.verify_evidence_cell', return_value=copy.deepcopy(claim)):
        return prepare_evidence_cells([{'sealed': 'fixture'}], now_ms=SIGNAL_MS)


class CaptureStore:
    def __init__(self):
        self.conn = sqlite3.connect(':memory:')

    @contextmanager
    def _connect(self):
        with self.conn:
            yield self.conn


@pytest.fixture
def capture_store():
    store = CaptureStore()
    try:
        yield store
    finally:
        store.conn.close()


def book_quote(now=SIGNAL_MS + 1):
    return {'exchange': 'binance', 'contract': 'BTCUSDT', 'bid': 100, 'ask': 100.1,
            'event_ms': now, 'update_id': 1}


def test_raw_bool_and_missing_forward_evidence_cannot_route():
    config, opportunities, _, _, _ = routing_fixture()
    forged = {'valid': True, 'economic_evidence_passed': True, 'paper_ready': True}
    prepared = prepare_evidence_cells([forged], now_ms=SIGNAL_MS)
    assert route(opportunities, prepared, config, SIGNAL_MS).action == 'ABSTAIN'
    assert route(opportunities, [forged], config, SIGNAL_MS).action == 'ABSTAIN'


@pytest.mark.parametrize('change', [
    {'economic_evidence_passed': False}, {'paper_ready': False}, {'valid': False},
    {'cost_hash': ''},
    {'scope': {'method': 'sweep_reclaim'}}, {'validity_ms': {'start_ms': 1, 'end_ms': SIGNAL_MS}},
])
def test_incomplete_or_changed_verified_cells_abstain(change):
    config, opportunities, _, claim, _ = routing_fixture()
    claim.update(change)
    assert route(opportunities, prepared_claim(claim), config, SIGNAL_MS).action == 'ABSTAIN'


@pytest.mark.parametrize('field', ['engine_hash', 'config_hash', 'cost_hash'])
def test_historically_verified_obsolete_financial_binding_abstains(field):
    config, _, selected, claim, _ = routing_fixture()
    claim[field] = 'historically-verified-obsolete-' + field
    prepared = prepared_claim(claim)
    checked = prepared.claims()[0]
    assert checked['valid'] and checked['economic_evidence_passed']
    assert not checked['paper_ready']
    assert 'current_financial_' + field.removesuffix('_hash') + '_changed' in checked['blocking_reasons']
    assert route([selected], prepared, config, SIGNAL_MS + 1).action == 'ABSTAIN'


@pytest.mark.parametrize('attribute,changes,expected', [
    ('PAPER_PORTFOLIO', {'risk_per_trade_pct': .5}, ['config']),
    ('LEARNING', {'fee_bps_per_side': 5}, ['config', 'cost']),
    ('LEARNING', {'slippage_bps_per_side': 3}, ['config', 'cost']),
    ('LEARNING', {'funding_bps_per_8h': 2}, ['config', 'cost']),
    ('EXECUTION', {'quote_max_age_ms': 1000}, ['config', 'cost']),
    ('PAPER_TRACKER', {'horizon_bars': 100}, ['config']),
    ('TRADE_LIFECYCLE', {'partial_tp_fraction': .25}, ['config']),
    ('LIVE_PRICES', {'stale_seconds': 30}, ['config']),
])
def test_financial_configuration_changes_block_old_evidence_after_refresh(monkeypatch, attribute, changes, expected):
    import learning.research.economic_portfolio as portfolio
    config, _, selected, claim, _ = routing_fixture()
    monkeypatch.setattr(portfolio, attribute, replace(getattr(portfolio, attribute), **changes))
    prepared = prepared_claim(claim)
    assert selected['routing_config_hash'] == config.fingerprint()
    assert all('current_financial_' + key + '_changed' in prepared.claims()[0]['blocking_reasons'] for key in expected)
    assert not prepared.claims()[0]['paper_ready']
    assert route([selected], prepared, config, SIGNAL_MS + 1).action == 'ABSTAIN'


def test_current_full_engine_change_blocks_with_unchanged_routing_engine(monkeypatch):
    import learning.research.economic_portfolio as portfolio
    config, _, selected, claim, _ = routing_fixture()
    monkeypatch.setattr(portfolio, 'engine_fingerprint', lambda: 'new-full-financial-engine')
    prepared = prepared_claim(claim)
    assert selected['routing_engine_hash'] == prepared.financial_binding()['routing_engine_hash']
    assert prepared.claims()[0]['blocking_reasons'] == ['current_financial_engine_changed']
    assert route([selected], prepared, config, SIGNAL_MS + 1).action == 'ABSTAIN'


def test_direct_flags_or_missing_binding_cannot_forge_prepared_snapshot():
    config, _, selected, claim, prepared = routing_fixture()
    forged = EvidenceCells(encode([claim]), SIGNAL_MS, prepared.financial_binding_json)
    assert route([selected], forged, config, SIGNAL_MS).to_dict()['reason'] == 'evidence_not_prepared'
    assert route([selected], replace(prepared, financial_binding_json='{}'), config, SIGNAL_MS).action == 'ABSTAIN'
    changed = copy.deepcopy(claim)
    changed['engine_hash'] = 'tampered-engine'
    assert route([selected], replace(prepared, claims_json=encode([changed])), config, SIGNAL_MS).action == 'ABSTAIN'


def test_ledger_location_does_not_change_financial_binding(monkeypatch):
    import learning.research.economic_portfolio as portfolio
    before = current_financial_binding()
    monkeypatch.setattr(portfolio, 'LEARNING', replace(portfolio.LEARNING, database_path='temporary-research-only.db'))
    assert current_financial_binding() == before


def test_verification_is_prepared_once_outside_matching(monkeypatch, capture_store):
    config, opportunities, _, claim, _ = routing_fixture()
    import learning.economics.evidence as gates
    calls = []
    monkeypatch.setattr(gates, 'verify_evidence_cell', lambda cell, **kwargs: calls.append(cell) or claim)
    prepared = prepare_evidence_cells([{'sealed': 'fixture'}], now_ms=SIGNAL_MS)
    decision = route(opportunities, prepared, config, SIGNAL_MS)
    recorder = ShadowRecorder(capture_store, config, clock=lambda: SIGNAL_MS)
    recorder.capture(opportunities, decision)

    def forbidden(*args, **kwargs):
        raise AssertionError('Heavy evidence work entered the matching path')
    from pathlib import Path
    import learning.research.economic_portfolio as portfolio
    import learning.capture.market_router as router
    monkeypatch.setattr(gates, 'verify_evidence_cell', forbidden)
    monkeypatch.setattr(gates, 'evaluate_economic_evidence', forbidden)
    monkeypatch.setattr(portfolio, 'current_financial_binding', forbidden)
    monkeypatch.setattr(portfolio, 'engine_fingerprint', forbidden)
    monkeypatch.setattr(router, 'engine_hash', forbidden)
    monkeypatch.setattr(Path, 'read_bytes', forbidden)
    assert route(opportunities, prepared, config, SIGNAL_MS).action == 'SELECT'
    allowed, reason = validate_pilot_entry(decision.decision_id, prepared, recorder=recorder,
        quote=book_quote(), now_ms=SIGNAL_MS + 1, config=config, account_risk_cap_pct=.25, current_max_leverage=10)
    assert allowed, reason
    assert len(calls) == 1


def test_router_decision_is_immutable_and_duplicate_conflicts_abstain():
    config, opportunities, selected, _, prepared = routing_fixture()
    decision = route(opportunities + opportunities, prepared, config, SIGNAL_MS)
    assert decision.action == 'SELECT'
    changed = copy.deepcopy(selected)
    changed['plan']['entry'] += 1
    conflict = route(opportunities + [changed], prepared, config, SIGNAL_MS)
    assert conflict.to_dict()['reason'] == 'conflicting_duplicate'
    with pytest.raises(AttributeError):
        decision.payload_json = '{}'
    opposing = copy.deepcopy(next(r for r in opportunities if r['method'] == 'sweep_reclaim' and r['side'] == 'SHORT'))
    opposing['status'] = 'accepted'
    observations = [opposing if r['candidate_id'] == opposing['candidate_id'] else r for r in opportunities]
    assert route(observations, prepared, config, SIGNAL_MS).to_dict()['reason'] == 'opposing_candidates'


@pytest.mark.parametrize('field,value', [('trend_regime', 'TRANSITION'), ('volatility_regime', 'HIGH_VOL'),
                                         ('regime_quality', 'PARTIAL')])
def test_transition_high_vol_and_missing_regime_fail_closed(field, value):
    config, observations, _, _, prepared = routing_fixture()
    for row in observations:
        row['regime'][field] = value
    assert route(observations, prepared, config, SIGNAL_MS).action == 'ABSTAIN'


def test_capture_is_complete_idempotent_immutable_and_hash_verified(capture_store):
    config, opportunities, _, _, prepared = routing_fixture(mode='shadow')
    recorder = ShadowRecorder(capture_store, config, clock=lambda: SIGNAL_MS)
    decision = route(opportunities, prepared, config, SIGNAL_MS)
    assert recorder.capture(opportunities, decision)['captured'] == 6
    assert recorder.capture(opportunities, decision)['duplicate'] is True
    proof = recorder.receipt(SIGNAL_MS, SIGNAL_MS + 1, expected_decisions=1, expected_opportunities=6,
                             now_ms=SIGNAL_MS + 1)
    assert proof['status'] == 'complete' and proof['missing_capture'] == 0
    assert verify_capture_receipt(proof, recorder=recorder, now_ms=SIGNAL_MS + 1)['valid']
    assert not verify_capture_receipt(proof)['valid']
    tampered = {**proof, 'decision_count': 2}
    assert not verify_capture_receipt(tampered, recorder=recorder, now_ms=SIGNAL_MS + 1)['valid']
    unknown = recorder.receipt(SIGNAL_MS, SIGNAL_MS + 1, now_ms=SIGNAL_MS + 1)
    assert unknown['missing_capture'] is None and unknown['status'] == 'insufficient_capture'
    with pytest.raises(sqlite3.IntegrityError, match='immutable'):
        capture_store.conn.execute('DELETE FROM market_router_decisions')
    assert recorder.summarize()['opportunity_count'] == 6


def test_capture_rejects_missing_candidates_backdating_and_known_outcomes(capture_store):
    config, observations, selected, _, prepared = routing_fixture()
    recorder = ShadowRecorder(capture_store, config, clock=lambda: SIGNAL_MS)
    incomplete = route([selected], prepared, config, SIGNAL_MS)
    with pytest.raises(ValueError, match='all method'):
        recorder.capture([selected], incomplete)
    decision = route(observations, prepared, config, SIGNAL_MS)
    with pytest.raises(ValueError, match='backdated'):
        recorder.capture(observations, decision, now_ms=SIGNAL_MS - 10_000)
    selected['net_r'] = 2
    changed = route(observations, prepared, config, SIGNAL_MS)
    with pytest.raises(ValueError, match='Outcome'):
        recorder.capture(observations, changed)
    assert recorder.summarize()['decision_count'] == 0


def test_capture_after_existing_paper_fill_is_blocked(capture_store):
    config, observations, _, _, prepared = routing_fixture()
    with capture_store._connect() as conn:
        conn.execute('CREATE TABLE paper_trades(exchange,symbol,signal_time_ms,fill_time_ms,exit_time_ms)')
        conn.execute('INSERT INTO paper_trades VALUES (?,?,?,?,?)', ('binanceusdm', 'BTC/USDT:USDT', SIGNAL_MS, SIGNAL_MS, None))
    recorder = ShadowRecorder(capture_store, config, clock=lambda: SIGNAL_MS)
    with pytest.raises(ValueError, match='already exists'):
        recorder.capture(observations, route(observations, prepared, config, SIGNAL_MS))


def test_pilot_caps_scope_quote_age_and_rollback_preserve_exit_and_ledger(capture_store):
    config, observations, _, _, prepared = routing_fixture()
    recorder = ShadowRecorder(capture_store, config, clock=lambda: SIGNAL_MS)
    decision = route(observations, prepared, config, SIGNAL_MS)
    recorder.capture(observations, decision)
    arguments = {'recorder': recorder, 'quote': book_quote(), 'now_ms': SIGNAL_MS + 1, 'config': config,
                 'account_risk_cap_pct': .25, 'current_max_leverage': 10}
    assert validate_pilot_entry(decision.decision_id, prepared, **arguments)[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'account_risk_cap_pct': .1})[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'current_max_leverage': 5})[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'existing_position': True})[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'config': replace(config, pilot_symbols=('ETH/USDT',))})[0]
    wrong_contract = {**book_quote(), 'contract': 'ETHUSDT'}
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'quote': wrong_contract})[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'quote': wrong_contract}, for_exit=True)[0]
    with capture_store._connect() as conn:
        conn.execute('CREATE TABLE paper_portfolio_positions(position,status)')
        conn.execute("INSERT INTO paper_portfolio_positions VALUES ('original','OPEN')")
    recorder.monitor({'missing_fraction': .1, 'latency_p95_ms': 10, 'drawdown_pct': 0}, now_ms=SIGNAL_MS + 1)
    assert not validate_pilot_entry(decision.decision_id, prepared, **arguments)[0]
    assert validate_pilot_entry(decision.decision_id, prepared, **arguments, for_exit=True)[0]
    assert not validate_pilot_entry(decision.decision_id, prepared, **{**arguments, 'quote': book_quote(SIGNAL_MS - 10_000)}, for_exit=True)[0]
    assert capture_store.conn.execute('SELECT * FROM paper_portfolio_positions').fetchall() == [('original', 'OPEN')]


def test_transition_holdout_does_not_fit_future_pairs_and_rows_sum_one():
    from learning.regime import effective_regime_version
    states = ['RANGE', 'RANGE', 'TREND_UP', 'TREND_DOWN', 'TREND_DOWN']
    rows = [{'event_time_ms': SIGNAL_MS + i * BAR_MS, 'observed_at_ms': SIGNAL_MS + i * BAR_MS,
             'exchange': 'binance', 'symbol': 'BTC/USDT', 'timeframe': '5m',
             'regime_version': effective_regime_version(), 'market_regime': state}
            for i, state in enumerate(states)]
    report = transition_diagnostics(rows, train_end_ms=SIGNAL_MS + 2 * BAR_MS, as_of_ms=SIGNAL_MS + 4 * BAR_MS)
    assert report['training_counts']['RANGE']['TREND_UP'] == 1
    assert report['training_counts']['TREND_UP']['TREND_DOWN'] == 0
    assert report['holdout_count'] == 2 and report['holdout_log_loss'] is not None
    assert all(sum(row.values()) == pytest.approx(1) for row in report['probabilities'].values())
    assert report['uncertainty']['HIGH_VOL']['prior_only'] is True
    future = {**rows[-1], 'event_time_ms': SIGNAL_MS + 10 * BAR_MS, 'observed_at_ms': SIGNAL_MS + 10 * BAR_MS}
    extended = transition_diagnostics([*rows, future], train_end_ms=SIGNAL_MS + 2 * BAR_MS, as_of_ms=SIGNAL_MS + 4 * BAR_MS)
    assert extended['probabilities'] == report['probabilities']
    assert report['price_or_win_probability'] is False
    delayed = copy.deepcopy(rows)
    delayed[1]['observed_at_ms'] = SIGNAL_MS + 3 * BAR_MS
    late_report = transition_diagnostics(delayed, train_end_ms=SIGNAL_MS + 2 * BAR_MS, as_of_ms=SIGNAL_MS + 4 * BAR_MS)
    assert late_report['training_counts']['RANGE']['TREND_UP'] == 0

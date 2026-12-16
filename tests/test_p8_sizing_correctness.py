"""P8 integration: switches affect computation; preview matches real allocation."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from agent_wave_tracker import WaveTrackerAgent
from config import LEARNING, PAPER_PORTFOLIO, PAPER_TRACKER
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from learning.risk_engine import RiskEngine
from learning.research.scalp_research import engine_fingerprint
from scanner.scalp_engine import ScalpSignal, ScalpRSISnapshot, ScalpTradePlan
import scanner.scalp_engine as scalp_engine


def frame():
    return pd.DataFrame({'open': [100.0]*30, 'high': [100.2]*30, 'low': [99.8]*30,
                         'close': [100.0]*30, 'volume': [100.0]*30})


def test_disabled_indicators_are_not_computed_or_applied():
    history = frame()
    fvg = [{'type': 'BULLISH', 'bottom': 99.5, 'top': 99.7}]
    cfg = replace(scalp_engine.SCALP, fvg_enabled=False, vwap_enabled=False)
    with patch.object(scalp_engine, 'SCALP', cfg), \
         patch.object(scalp_engine, 'compute_fair_value_gaps', side_effect=AssertionError('disabled FVG computed')), \
         patch.object(scalp_engine, 'compute_micro_vwap', side_effect=AssertionError('disabled VWAP computed')), \
         patch.object(scalp_engine, 'determine_tide', return_value='BULLISH'), \
         patch.object(scalp_engine, 'compute_rsi_snapshot', return_value=ScalpRSISnapshot(rsi_1m=5,rsi_5m=20)):
        signal = scalp_engine.evaluate_scalp_signal('BTC/USDT', SimpleNamespace(), {'1m':history,'5m':history})
        assert signal is not None
        assert signal.fvg_zone is None and signal.vwap_deviation is None
        assert not any('FVG' in v or 'VWAP' in v for v in signal.confluence_factors)
        plan = scalp_engine._build_scalp_trade_plan('LONG',100,history,fvgs=fvg)
        assert plan.basis != 'fvg'
    with patch.object(scalp_engine, 'SCALP', replace(cfg, fvg_enabled=True)):
        assert scalp_engine._build_scalp_trade_plan('LONG',100,history,fvgs=fvg).basis == 'fvg'


def test_research_identity_changes_when_indicator_settings_change():
    before = engine_fingerprint()
    with patch('config.SCALP', replace(scalp_engine.SCALP, fvg_enabled=not scalp_engine.SCALP.fvg_enabled)):
        assert engine_fingerprint() != before


def fixture_tracker(tmp_path, side, *, leverage=12.345):
    store = LearningStore(str(tmp_path/'paper.db'))
    config = replace(PAPER_PORTFOLIO, correlation_limit_enabled=False, max_margin_per_trade_pct=1)
    costs = replace(LEARNING, funding_bps_per_8h=5)
    tracker = PaperTradeTracker(store, PAPER_TRACKER, learning_config=costs, portfolio_config=config)
    stop,target = (99,102) if side == 'LONG' else (101,98)
    plan = ScalpTradePlan(side=side,entry=100,stop_loss=stop,take_profit=target,
                          risk_reward=2,basis='test',entry_low=99.9,entry_high=100.1)
    signal = ScalpSignal(symbol='BTC/USDT',tide='BULLISH' if side=='LONG' else 'BEARISH',
                         rsi=ScalpRSISnapshot(),ripple_confirmed=True,trade_plan=plan)
    # Contract size != 1 verifies contract quantity versus base quantity.
    bundle = SimpleNamespace(max_leverage=leverage,ohlcv={},execution_rules={
        'quantity_step': .001,'contract_size': 10,'min_notional': 5,'min_quantity': .001})
    stamp = 1_900_000_000_000
    tracker.register_scalp_setups(exchange='binance',scalp_signals=[signal],now_ms=stamp,
                                  universe={'BTC/USDT':bundle})
    agent = WaveTrackerAgent.__new__(WaveTrackerAgent)
    agent.portfolio, agent.learning_config, agent.capital = tracker.portfolio, costs,100
    with store._connect() as conn:
        trade = dict(conn.execute('SELECT * FROM paper_trades').fetchone())
    return tracker,agent,trade,stamp


@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_agent_preview_matches_actual_bid_ask_allocation(tmp_path,side):
    tracker,agent,trade,stamp = fixture_tracker(tmp_path,side)
    snapshot = tracker.portfolio.snapshot()
    bid,ask = 100,100.01
    entry = ask if side == 'LONG' else bid
    preview = agent.calculate_position_sizing(entry,trade['stop_loss'],snapshot=snapshot,trade=trade)
    assert 'error' not in preview
    result = tracker.update_with_live_prices({'BTC/USDT': {'bid':bid,'ask':ask,
        'event_ms':stamp+1,'update_id':1,'source':'book_ws'}},now_ms=stamp+1)
    assert result['filled'] == 1
    with tracker.store._connect() as conn:
        position = dict(conn.execute('SELECT * FROM paper_portfolio_positions').fetchone())
    expected = preview['risk_calculation']
    for key in ('quantity','notional_usdt','risk_budget_usdt','estimated_costs_usdt','total_risk_at_stop_usdt'):
        assert position[key] == pytest.approx(expected[key], abs=1e-10)
    assert position['actual_risk_usdt'] == pytest.approx(expected['stop_risk_usdt'])
    assert position['margin_usdt'] == pytest.approx(expected['margin_required_usdt'])
    execution = json.loads(position['execution_json'])
    assert execution['sizing_version'] == 'single-entry-risk-v2'
    assert execution['filled_quantity']*10 == pytest.approx(position['quantity'])
    assert preview['recommended_leverage'] <= 12.345
    assert position['total_risk_at_stop_usdt'] <= position['risk_budget_usdt']+1e-9


def test_same_side_and_circuit_breaker_limits_affect_preview(tmp_path):
    tracker,agent,trade,_ = fixture_tracker(tmp_path,'LONG')
    account = tracker.portfolio.snapshot()
    account.update(long_open_risk_usdt=2.95, max_same_side_open_risk_usdt=3)
    preview = agent.calculate_position_sizing(100,99,snapshot=account,trade=trade)
    assert preview['risk_usdt'] <= .05+1e-9
    account['circuit_breaker'] = {'allowed':False,'budget_multiplier':0}
    blocked = agent.calculate_position_sizing(100,99,snapshot=account,trade=trade)
    assert 'error' in blocked and blocked['notional_usdt'] == 0


def test_min_notional_rejection_matches_preview_and_allocator(tmp_path):
    tracker,agent,trade,stamp = fixture_tracker(tmp_path,'LONG')
    trade['exchange_rules_json'] = json.dumps({'min_notional':1000})
    with tracker.store._connect() as conn:
        conn.execute('UPDATE paper_trades SET exchange_rules_json=?',(trade['exchange_rules_json'],))
    preview = agent.calculate_position_sizing(100,99,snapshot=tracker.portfolio.snapshot(),trade=trade)
    assert 'error' in preview and preview['notional_usdt'] == 0
    tracker.update_with_live_prices({'BTC/USDT': {'bid':100,'ask':100,'event_ms':stamp+1,
        'update_id':1}},now_ms=stamp+1)
    with tracker.store._connect() as conn:
        row = conn.execute('SELECT * FROM paper_portfolio_positions').fetchone()
        assert row['allocation_status'] == 'REJECTED_EXCHANGE_RULES'
        assert json.loads(row['execution_json'])['reason'] == 'below_min_notional'


@pytest.mark.parametrize('field,value', [('fee_bps_per_side',float('nan')),
    ('slippage_bps_per_side',-1),('max_leverage_allowed',True),('entry_price',True),
    ('side','UNKNOWN'),('holding_hours',float('inf')),('visible_depth_notional',0)])
def test_invalid_inputs_never_produce_size(field,value):
    kwargs = dict(symbol='BTC/USDT',side='LONG',entry_price=100,stop_loss=99,
                  account_snapshot={'realized_balance_usdt':100,'risk_equity_usdt':100})
    kwargs[field]=value
    result = RiskEngine.calculate_trade_risk(**kwargs)
    assert result.status != 'APPROVED' and result.quantity == 0
    json.dumps(result.to_dict(),allow_nan=False)


def test_funding_and_legacy_spread_do_not_expand_size():
    kwargs = dict(symbol='BTC/USDT',side='SHORT',entry_price=100,stop_loss=101,
        max_margin_per_trade_pct=100,account_snapshot={'realized_balance_usdt':100})
    base = RiskEngine.calculate_trade_risk(**kwargs)
    funded = RiskEngine.calculate_trade_risk(**kwargs, funding_bps_per_8h=10,holding_hours=16)
    legacy = RiskEngine.calculate_trade_risk(**kwargs,spread_bps_at_signal=10,execution_model='candle-confirmed')
    assert funded.quantity < base.quantity and legacy.quantity < base.quantity
    assert base.margin_required_usdt == base.notional_usdt  # 1x is enough


def test_configured_risk_cap_is_shared_by_default_preview_and_allocation(tmp_path):
    tracker,agent,trade,stamp = fixture_tracker(tmp_path,'LONG')
    tracker.portfolio.config = replace(tracker.portfolio.config,
        risk_per_trade_pct=.25, max_margin_per_trade_pct=100)
    preview = agent.calculate_position_sizing(100,99,snapshot=tracker.portfolio.snapshot(),trade=trade)
    assert preview['risk_calculation']['risk_budget_usdt'] == .25
    assert preview['risk_pct'] == .25
    tracker.update_with_live_prices({'BTC/USDT':{'bid':100,'ask':100,'event_ms':stamp+1,
        'update_id':1}},now_ms=stamp+1)
    with tracker.store._connect() as conn:
        position = conn.execute('SELECT * FROM paper_portfolio_positions').fetchone()
        assert position['quantity'] == pytest.approx(preview['quantity'])
        assert position['risk_budget_usdt'] == .25
        assert position['total_risk_at_stop_usdt'] <= .25+1e-9


def test_available_margin_never_exceeds_equity_less_reserved_margin():
    result = RiskEngine.calculate_trade_risk(symbol='BTC/USDT',side='LONG',entry_price=100,
        stop_loss=99,max_margin_per_trade_pct=100,max_leverage_allowed=1,
        account_snapshot={'realized_balance_usdt':100,'risk_equity_usdt':90,
                          'reserved_margin_usdt':80,'free_margin_usdt':100})
    assert result.status == 'APPROVED'
    assert result.free_margin_usdt <= 10
    assert result.margin_required_usdt <= 10
    assert result.notional_usdt <= 10

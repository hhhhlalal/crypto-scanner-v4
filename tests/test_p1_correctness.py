"""Regression contracts for the P1 correctness audit (offline, no trading)."""
import asyncio
import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
import pytest

from ai.scanner_review import review_setup, portfolio_context
from config import LEARNING
from learning._portfolio_equity import position_mark_at
from learning._portfolio_helpers import realized_partial_r
from learning._portfolio_reporting import live_metrics
from learning.trainer import AdaptiveTrainer
from scoring.models import ScoreResult, TradePlan
from scoring.setup_finalizer import finalize_setup_score
from scanner.scalp_engine import _compute_rsi
from market.taker_flow import normalize_taker_flow


def score():
    plan = TradePlan('LONG', 100, 98, 104, 106, 2, 3, 1,
                     current_price=100, entry_low=99, entry_high=101)
    return ScoreResult('BTC/USDT', 80, 80, 60, 50, 80, None,
                       'STRONG_BULLISH', plan, actionable=True,
                       ml_features={'rsi_1h': 55, 'adx_1h': 30, 'trend_score': 80,
                                    'buy_pressure_pct': 80, 'large_trade_ratio': 0,
                                    'cumulative_volume_delta_1h': 0})


def board():
    return {'portfolio': dict(open_positions=2, open_risk_pct=1.5, total_exposure_pct=40,
                             current_drawdown_pct=-3, free_balance_usdt=80,
                             equity_usdt=97, missing_marks=0)}


@pytest.mark.parametrize('action,actionable', [('SKIP', False), ('WAIT', False),
                                               ('ENTER_SHORT', True), ('ENTER_LONG', True)])
@pytest.mark.parametrize('mode', ['shadow', 'veto'])
def test_ai_only_vetoes_and_never_reprices(action, actionable, mode):
    s = score()
    before = copy.deepcopy(s.trade_plan)
    decision = SimpleNamespace(action=action, is_actionable=actionable, is_approved=True,
                               veto_reasons=[], modifications=['change entry'],
                               entry_price=900, position_size_pct=5)
    brain = SimpleNamespace(evaluate_symbol=AsyncMock(return_value=decision))
    audit = asyncio.run(review_setup(brain, s, board(), mode=mode))
    assert audit['state'] == 'evaluated'
    assert s.trade_plan == before
    assert s.actionable == (mode == 'shadow' or action == 'ENTER_LONG')
    ctx = brain.evaluate_symbol.call_args.kwargs
    assert ctx['current_price'] == 100
    assert ctx['portfolio_state']['equity'] == 97
    assert ctx['portfolio_state']['total_exposure_pct'] == 40
    assert ctx['portfolio_state']['current_drawdown_pct'] == 3
    assert not audit['prices_applied'] and not audit['sizing_applied']


def test_ai_missing_equity_and_timeout_fail_closed_in_veto():
    b = board(); b['portfolio']['missing_marks'] = 1
    with pytest.raises(ValueError):
        portfolio_context(b)
    async def delayed(**kwargs):
        await asyncio.sleep(1)
    s = score()
    audit = asyncio.run(review_setup(SimpleNamespace(evaluate_symbol=delayed), s, board(),
                                    mode='veto', timeout_seconds=.001))
    assert not s.actionable and audit['error'] == 'TimeoutError'


def buckets():
    return [dict(timestamp=900000*(i+1), buyVol='30', sellVol='10') for i in range(5)]


def test_taker_one_hour_uses_four_closed_intervals():
    f = normalize_taker_flow('BTC/USDT', buckets(), '15m', 4, 4500000)
    assert f.window_ms == 3600000 and f.window_end_ms == 4500000
    assert f.cumulative_volume_delta_1h == 80 and f.buy_pressure_pct == 75
    assert f.large_trade_ratio is None
    assert normalize_taker_flow('BTC', buckets(), '15m', 2, 4500000).cumulative_volume_delta_1h is None


@pytest.mark.parametrize('kind', ['gap', 'conflict', 'nan', 'negative', 'future', 'stale', 'missing'])
def test_bad_taker_windows_are_unavailable(kind):
    rows = buckets(); now = 4500000
    if kind == 'gap': rows.pop(1)
    if kind == 'missing': rows = rows[:2]
    if kind == 'conflict': rows.append({**rows[0], 'buyVol': '500'})
    if kind == 'nan': rows[0]['buyVol'] = 'NaN'
    if kind == 'negative': rows[0]['sellVol'] = '-1'
    if kind == 'future': rows[0]['timestamp'] = now + 1
    if kind == 'stale': now += 3600000
    assert normalize_taker_flow('BTC', rows, '15m', 4, now) is None


def test_direction_features_are_not_mutated_after_prediction():
    s = score(); before = dict(s.ml_features)
    f = normalize_taker_flow('BTC', buckets(), '15m', 4, 4500000)
    finalize_setup_score(s, None, f)
    assert s.ml_features == before
    assert s.setup_features['buy_pressure_pct'] == 75
    assert s.setup_features['cumulative_volume_delta_1h'] == 80
    assert s.setup_features['large_trade_ratio'] is None


@pytest.mark.parametrize('side,price', [('LONG', 104), ('SHORT', 96)])
def test_partial_actual_fill_matches_open_pnl(side, price):
    row = dict(entry_price=100, stop_loss=98 if side == 'LONG' else 102, side=side,
               tracker_live_mark_price=100, tracker_live_mark_source='test',
               tracker_status='PARTIAL_OPEN', partial_tp_fraction=.5,
               partial_tp_r=.8, partial_realized_r=2, partial_exit_price=price,
               tracker_cost_r=.1, actual_risk_usdt=1)
    assert live_metrics(row)['unrealized_pnl_usdt'] == pytest.approx(.9)
    row['partial_realized_r'] = None
    assert realized_partial_r(row) == 2
    row['partial_exit_price'] = None
    assert realized_partial_r(row) == .8


def test_marks_require_timestamp_and_freshness():
    now = 1700000000000
    row = dict(entry_price=100, symbol='BTC/USDT', exchange='binance', timeframe='1h',
               tracker_live_mark_price=130, tracker_live_mark_time_ms=now,
               tracker_live_mark_source='test', tracker_last_mark_price=None,
               tracker_last_evaluated_ms=None)
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: None))
    assert position_mark_at(None, conn, row, now, prefer_live=True) == (130, 'test', False)
    for stamp in (None, now-86400000, now+1):
        row['tracker_live_mark_time_ms'] = stamp
        assert position_mark_at(None, conn, row, now, prefer_live=True)[2]


def test_flat_rsi_is_neutral_after_warmup():
    r = _compute_rsi(pd.Series([100.] * 40), 14)
    assert r.iloc[:14].isna().all() and r.iloc[14:].eq(50).all()
    assert _compute_rsi(pd.Series(range(40)), 14).iloc[-1] == 100
    assert _compute_rsi(pd.Series(range(40, 0, -1)), 14).iloc[-1] == 0


def test_walk_forward_calibrates_before_each_test_window():
    trainer = AdaptiveTrainer(None, replace(LEARNING, label_timeframe='1h', label_horizon_bars=1))
    trainer.feature_order = ['identity']
    frame = pd.DataFrame({'identity': np.arange(1000), 'event_time_ms': np.arange(1000)*3600000,
                          'label': np.arange(1000)%2, 'sample_weight': 1.})
    frame['label_available_at_ms'] = frame.event_time_ms + 3600000
    # A delayed label must never enter the early fit, despite an old event time.
    frame.loc[0, 'label_available_at_ms'] = 10**15
    folds = []
    def fit(lgb, xgb, X, y, w):
        assert 0 not in X[:, 0]
        calls = []
        folds.append((X[:, 0].copy(), calls))
        def predict(data, **kw):
            calls.append(data[:, 0].copy())
            return np.column_stack([np.full(len(data), .6)]*2)
        return SimpleNamespace(predict=predict)
    with patch.object(trainer, '_fit_ensemble', side_effect=fit), \
         patch('learning.trainer.evaluate_probability_signals', return_value={}):
        result = trainer._walk_forward(frame)
    assert result['folds'] == 3
    for train, (test, calibration) in folds:
        assert train.max() < calibration.min() < calibration.max() < test.min()
    train, calibration, test = trainer._chronological_split(frame)
    assert 0 not in train.identity.values
    assert train.label_available_at_ms.max() < calibration.event_time_ms.min()
    assert calibration.label_available_at_ms.max() < test.event_time_ms.min()


def test_calibration_accepts_scalar_legacy_and_ensemble_vector():
    apply = AdaptiveTrainer._apply_calibration
    assert apply([.2, .8], 1., 0.) == pytest.approx([.2, .8])
    assert apply([[.2, .2], [.8, .8]], [.5, .5], 0.) == pytest.approx([.2, .8])
    with pytest.raises(ValueError): apply([[.2, .8]], [1.], 0.)


def test_real_model_bundle_roundtrip_and_backtest(tmp_path):
    import lightgbm as lgb
    import xgboost as xgb
    from scoring.ml_predictor import MLTrendPredictor
    from learning.feature_schema import MODEL_FEATURE_ORDER
    rng = np.random.default_rng(42)
    X = rng.normal(size=(100, len(MODEL_FEATURE_ORDER)))
    y = (X[:, 0] > 0).astype(int)
    path = str(tmp_path / 'model.txt')
    # Exercise the formerly undefined dependency flag in the offline trainer.
    booster = MLTrendPredictor.train(X, y, path, params={
        'objective': 'binary', 'verbosity': -1, 'num_threads': 1, 'min_data_in_leaf': 5})
    xb = xgb.train({'objective': 'binary:logistic', 'nthread': 1}, xgb.DMatrix(X, label=y),
                   num_boost_round=4)
    AdaptiveTrainer.EnsembleBooster(booster, xb).save_model(path)
    metadata = dict(feature_order=list(MODEL_FEATURE_ORDER), model_role='direction_probability',
                    strategy_version=LEARNING.strategy_version,
                    calibration={'coef': [.4, .6], 'intercept': .1},
                    evaluation_window={'test_start_ms': 50})
    (tmp_path / 'model.txt.meta.json').write_text(json.dumps(metadata))
    predictor = MLTrendPredictor(path, expected_strategy_version=LEARNING.strategy_version)
    assert predictor.is_ready
    expected = AdaptiveTrainer._apply_calibration(predictor.model.predict(X[50:]), [.4, .6], .1)
    assert predictor.predict_proba(dict(zip(MODEL_FEATURE_ORDER, X[50]))) == pytest.approx(expected[0])
    frame = pd.DataFrame(X, columns=MODEL_FEATURE_ORDER)
    frame['event_time_ms'] = np.arange(100)
    store = SimpleNamespace(load_training_frame=lambda *a, **kw: frame)
    trainer = AdaptiveTrainer(store, replace(LEARNING, active_model_path=path))
    with patch('learning.trainer.evaluate_probability_signals', return_value={}) as evaluate:
        result = trainer.backtest_active()
    assert result['status'] == 'ok' and result['samples'] == 50
    np.testing.assert_allclose(evaluate.call_args.args[1], expected)
    # Missing a head must make this two-head bundle unavailable, not crash/backtest another model.
    (tmp_path / 'model.txt.xgb').unlink()
    assert trainer.backtest_active()['status'] == 'unavailable_invalid_model_bundle'


def test_partial_equity_and_dashboard_use_same_executed_r():
    import test_portfolio_guard_intrabar as fixtures
    from learning._portfolio_equity import equity_state, observe_equity
    fx = fixtures.PortfolioGuardIntrabarTests(); fx.setUp()
    try:
        trade_id = fx._register_open('BTC/USDT:USDT')
        fx.tracker.portfolio.sync()
        now = fx.start_ms + 1000
        with fx.store._connect() as conn:
            conn.execute("""UPDATE paper_trades SET status='PARTIAL_OPEN', partial_time_ms=?,
                partial_realized_r=2, partial_exit_price=104, partial_tp_fraction=.5,
                partial_tp_r=.8, cost_r=.1 WHERE paper_trade_id=?""", (now, trade_id))
            # An account event at `now` records the peak (R4a: reads alone never do).
            eq = observe_equity(fx.tracker.portfolio, conn, now, prefer_live=True)
        with patch('learning._portfolio_reporting._now_ms', return_value=now):
            snap = fx.tracker.portfolio.snapshot()
        position = snap['positions'][0]
        assert eq['equity_usdt'] == pytest.approx(snap['equity_usdt'])
        assert position['net_r_live'] == pytest.approx(.9)
        assert position['unrealized_pnl_usdt'] == pytest.approx(.9 * position['actual_risk_usdt'])
        # One day later the mark is unavailable and cannot advance equity high-water mark.
        with fx.store._connect() as conn:
            conn.execute('UPDATE paper_trades SET live_mark_price=1000 WHERE paper_trade_id=?', (trade_id,))
            stale = equity_state(fx.tracker.portfolio, conn, now+86400000, prefer_live=True)
        assert stale['missing_marks'] == 1
        assert stale['equity_high_water_mark_usdt'] == eq['equity_high_water_mark_usdt']
    finally:
        fx.tearDown()


def test_taker_collector_requests_period_buckets_not_individual_trades():
    from data_collector.derivatives import fetch_taker_volume_flow
    from contextlib import asynccontextmanager
    from unittest.mock import MagicMock
    @asynccontextmanager
    async def response(*a, **kw):
        yield SimpleNamespace(status=200, json=AsyncMock(return_value=buckets()))
    session = SimpleNamespace(get=MagicMock(side_effect=response))
    collector = SimpleNamespace(_get_session=AsyncMock(return_value=session),
                                get_server_time_ms=AsyncMock(return_value=4500000),
                                _limiter=asyncio.Semaphore(1))
    config = SimpleNamespace(exchange_id='binance', testnet=False)
    flow_config = SimpleNamespace(taker_flow_limit=4, taker_flow_period='15m')
    def attr(name, default):
        return {'EXCHANGE': config, 'LIQUIDITY': flow_config}.get(name, default)
    with patch('data_collector.derivatives.get_collector_attr', side_effect=attr), \
         patch('data_collector.derivatives.time.time', return_value=4500):
        flow = asyncio.run(fetch_taker_volume_flow(collector, 'BTC/USDT:USDT'))
    assert flow.cumulative_volume_delta_1h == 80
    assert session.get.call_args.kwargs['params'] == dict(symbol='BTCUSDT', period='15m',
                                                        limit=5, endTime=4500000)


def test_scanner_contract_reaches_real_offline_ai_engine():
    from ai.context_builder import ContextBuilder
    from ai.decision_engine import AIDecisionEngine
    async def offline(_prompt):
        raise RuntimeError('offline fixture')
    builder = ContextBuilder()
    engine = AIDecisionEngine(llm_caller=offline)
    async def evaluate_symbol(**kwargs):
        ctx = await builder.build(**kwargs)
        assert ctx.atr_current == 1
        assert ctx.scalp_setup['direction'] == 'LONG'
        assert ctx.scalp_setup['score'] == 8
        return await engine.evaluate(ctx)
    s = score(); s.setup_score = 80
    b = board(); b['portfolio'].update(open_positions=0, total_exposure_pct=0, current_drawdown_pct=0)
    audit = asyncio.run(review_setup(SimpleNamespace(evaluate_symbol=evaluate_symbol), s, b))
    assert audit['state'] == 'evaluated', audit
    assert audit['action'] == 'ENTER_LONG'


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), True, None])
def test_invalid_drawdown_is_unavailable(bad):
    b = board(); b['portfolio']['current_drawdown_pct'] = bad
    with pytest.raises(ValueError):
        portfolio_context(b)

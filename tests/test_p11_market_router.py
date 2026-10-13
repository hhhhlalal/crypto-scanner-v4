"""Standalone P11 observations; routing and pilot integration remain deferred."""
from dataclasses import replace
from types import SimpleNamespace

import pandas as pd
import pytest

from config.router import RouterConfig
from learning.market_producers import (
    BAR_MS,
    METHODS,
    observe_market,
    select_observation_symbols,
    telemetry_quality,
)
from learning.regime import classify_regime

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

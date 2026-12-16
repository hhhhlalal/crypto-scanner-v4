import json
from dataclasses import replace, asdict
from unittest.mock import patch

import numpy as np
import pytest

from learning.research.scalp_research import (DAY, VERSION, HYPOTHESES, ResearchConfig, ScalpResearch,
    snapshot, compare, observation, encode, digest, engine_fingerprint, capture_plan)
from learning.store import LearningStore
import test_single_entry_execution as fixtures


def bars(side='LONG'):
    rows = [dict(event_time_ms=(i+1)*300000,open=100+i*.2,high=100.3+i*.2,
                 low=99.7+i*.2,close=100+i*.2,volume=100.) for i in range(30)]
    if side == 'SHORT':
        rows = [{**b,'open':210-b['open'],'close':210-b['close'],
                 'high':210-b['low'],'low':210-b['high']} for b in rows]
    return rows


@pytest.mark.parametrize('side', ['LONG','SHORT'])
def test_causal_snapshot_and_true_flow_provenance(side):
    history = bars(side)
    now = 31*300000
    sign = 1 if side=='LONG' else -1
    history[-1]['open'] -= sign*.1
    flow = dict(source='exchange_taker',window_end_ms=now-1000,observed_at_ms=now-500,imbalance=sign*.3)
    result = snapshot(history,now,side,flow=flow)
    assert result['decisions']['order_flow']['status']=='accepted'
    future = {**history[-1],'event_time_ms':now,'close':999}
    assert snapshot(history+[future],now,side,flow=flow)==result
    for bad in ({**flow,'observed_at_ms':now+1},{**flow,'window_end_ms':now-600000},
                {**flow,'imbalance':2},{**flow,'source':'candle_proxy'}):
        assert snapshot(history,now,side,flow=bad)['decisions']['order_flow']['status']=='missing_flow'


@pytest.mark.parametrize('kind', ['gap','duplicate','invalid','empty'])
def test_missing_history_never_qualifies(kind):
    history=bars()
    if kind=='gap': history.pop(-4)
    if kind=='duplicate': history[-4]=history[-5]
    if kind=='invalid': history[-2]['low']=999
    if kind=='empty': history=[]
    assert all(r['status']=='missing_history' for r in snapshot(history,9300000,'LONG')['decisions'].values())


@pytest.mark.parametrize('side', ['LONG','SHORT'])
def test_sweep_and_reclaim_are_directional(side):
    history=[dict(event_time_ms=(i+1)*300000,open=100,close=100,high=101,low=99,volume=100) for i in range(30)]
    history[-1].update(open=99.5,low=98.5,close=100)
    if side=='SHORT':
        history=[{**b,'open':200-b['open'],'close':200-b['close'],'high':200-b['low'],'low':200-b['high']} for b in history]
    assert snapshot(history,9300000,side)['decisions']['sweep_reclaim']['status']=='accepted'


def sample_rows(n=90):
    return [dict(trade_id=str(i), signal_ms=(20000+i)*DAY, horizon_ms=300000,
                 snapshot={'version':VERSION,'decisions':{name:{'status':'accepted' if i%2 else 'rejected'} for name in HYPOTHESES}},
                 outcome={'utility':1 if i%2 else -1,'stress':.8 if i%2 else -1.2,'filled':True}) for i in range(n)]


def small_config():
    return ResearchConfig(min_research=40,min_holdout=20,min_fills=5,min_days=7,min_blocks=2,
                          block_days=3,bootstrap_draws=100,forward_days=14)


def test_paired_cost_stress_and_missing_coverage():
    rows=sample_rows()
    report=compare(rows,'breakout_retest',small_config())
    assert report['passed'] and report['delta_net_r']==.5 and report['stress_net_r']==pytest.approx(.4)
    for r in rows[:10]: r['snapshot']['decisions']['breakout_retest']['status']='missing_history'
    assert not compare(rows,'breakout_retest',small_config())['passed']


def test_negative_stress_blocks_good_raw_result():
    rows=sample_rows()
    for r in rows: r['outcome']['stress']=-1
    assert not compare(rows,'breakout_retest',small_config())['passed']


def test_simultaneous_coins_do_not_manufacture_time_blocks():
    rows=sample_rows()
    for r in rows: r['signal_ms']=20000*DAY
    assert not compare(rows,'breakout_retest',small_config())['passed']


def test_holdout_is_locked_and_new_window_excludes_old_evidence(tmp_path):
    lab=ScalpResearch(LearningStore(str(tmp_path/'db')),config=small_config())
    rows=sample_rows()
    end=20100*DAY
    with patch.object(lab,'_rows',return_value=rows):
        first=lab.run(now_ms=end)
    assert first['status']=='review_candidate' and first['holdout_opened']
    with patch.object(lab,'_rows',side_effect=AssertionError('must not reopen')):
        assert lab.run()==first
    with patch.object(lab,'_rows',return_value=[]) as load:
        assert lab.run(new_window=True,now_ms=end+DAY)['status']=='insufficient_data'
        assert load.call_args.args[1]==end
    forward=lab.start_forward(now_ms=end+1)
    assert forward['start_ms']==end+1
    assert lab.start_forward(now_ms=end+5)==forward
    with pytest.raises(ValueError,match='still collecting'):
        lab.run(new_window=True,now_ms=end+2)


def test_research_failure_keeps_holdout_unopened(tmp_path):
    lab=ScalpResearch(LearningStore(str(tmp_path/'db')),config=small_config())
    rows=sample_rows()
    for r in rows: r['outcome']['utility']=-1; r['outcome']['stress']=-1
    with patch.object(lab,'_rows',return_value=rows):
        result=lab.run(now_ms=20100*DAY)
    assert result['status']=='not_validated' and not result['holdout_opened']
    with pytest.raises(ValueError,match='holdout'):
        lab.start_forward()


def test_changed_engine_blocks_enrollment(tmp_path):
    lab=ScalpResearch(LearningStore(str(tmp_path/'db')),config=small_config())
    with patch.object(lab,'_rows',return_value=sample_rows()): lab.run(now_ms=20100*DAY)
    with patch('learning.research.scalp_research.engine_fingerprint',return_value='changed'):
        with pytest.raises(ValueError,match='engine changed'):
            lab.start_forward(now_ms=20101*DAY)


def test_no_outcome_fabrication_from_pending_or_missing_costs():
    p=dict(signal_time_ms=100,tracking_horizon_bars=1,timeframe='5m',status='TP1',
           fill_time_ms=110,exit_time_ms=200,net_r=1,cost_r=.1,actual_entry_price=100,stop_loss=99)
    assert observation(p,now_ms=300100,extra_bps=6)['stress']==pytest.approx(.94)
    assert observation(p,now_ms=200,extra_bps=6) is None
    assert observation({**p,'cost_r':None},now_ms=300100,extra_bps=6) is None
    assert observation({**p,'status':'NO_FILL_EXPIRED','fill_time_ms':None},now_ms=300100,extra_bps=6)['utility']==0


def test_registration_captures_before_fill_and_missing_forecast_blocks_forward():
    fx=fixtures.SingleEntryExecutionTests(); fx.setUp()
    try:
        lab=ScalpResearch(fx.store,config=small_config())
        start=fx.stamp-1
        state=dict(version=VERSION,engine=engine_fingerprint(),config=asdict(small_config()),
                   selected='breakout_retest',forward={'start_ms':start,'end_ms':start+DAY})
        with fx.store._connect() as conn:
            conn.execute('INSERT INTO scalp_research_experiments VALUES (?,?,?, ?,NULL,NULL)',
                         (lab.scope,1,start,encode(state)))
        assert lab.forward_report(now_ms=start+2*DAY)['status']=='incomplete_capture'
        with fx.store._connect() as conn:
            conn.execute('DELETE FROM scalp_research_experiments')
            conn.execute('INSERT INTO scalp_research_experiments VALUES (?,?,?, ?,NULL,NULL)',
                         (lab.scope,1,start,encode(state)))
        sig=replace(fx.signal,symbol='ETH/USDT')
        result=fx.tracker.register_scalp_setups(exchange='binance',scalp_signals=[sig],now_ms=fx.stamp+1)
        assert result['registered']==1
        with fx.store._connect() as conn:
            assert conn.execute('SELECT COUNT(*) FROM scalp_research_captures').fetchone()[0]==1
            with pytest.raises(Exception,match='immutable'):
                conn.execute("UPDATE scalp_research_captures SET snapshot_json='{}'")
    finally:
        fx.doCleanups()

from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json

import numpy as np
import pandas as pd
import pytest

from config import ECONOMIC_LEARNING
from learning.training.regime_calibration import CalibrationGuard, calibration_guard, reliability
from learning.training.adaptive_cycle import AdaptiveCycle, DAY
from learning.store import LearningStore


def cohort(n=120):
    fill=np.array([i%3!=0 for i in range(n)],dtype=float)
    profit=np.where(fill,np.arange(n)%2,np.nan)
    frame=pd.DataFrame(dict(event_time_ms=np.arange(n)*3600000,fill_label=fill,
                            profit_label=profit,regime=['TREND_UP__NORMAL_VOL']*n))
    candidate={'fill':np.where(fill,.99,.01),'profit':np.where(profit==1,.99,.01)}
    control={'fill':np.full(n,.6),'profit':np.full(n,.5)}
    return frame,dict(candidate=candidate,control=control)


def test_guard_checks_heads_on_correct_denominators():
    frame,predictions=cohort()
    report=calibration_guard(frame,predictions)
    assert report['passed']
    group=report['groups']['TREND_UP']
    assert group['fill']['candidate']['samples']==120
    assert group['profit']['candidate']['samples']==80
    # No-fill profit predictions must not contaminate conditional profit calibration.
    predictions['candidate']['profit'][frame.fill_label==0]=np.nan
    assert calibration_guard(frame,predictions)['passed']


def test_aggregate_gain_cannot_hide_regime_regression():
    frame,predictions=cohort(240)
    frame.loc[120:,'regime']='TREND_DOWN__HIGH_VOL'
    predictions['candidate']['profit'][120:]=1-predictions['candidate']['profit'][120:]
    report=calibration_guard(frame,predictions)
    assert not report['passed']
    assert not report['groups']['TREND_DOWN']['passed']


@pytest.mark.parametrize('kind',['unknown','few','single_class','single_time'])
def test_insufficient_regime_evidence_blocks(kind):
    frame,predictions=cohort()
    if kind=='unknown': frame['regime']='UNKNOWN'
    if kind=='few': frame.loc[:10,'regime']='RANGE'
    if kind=='single_class': frame['fill_label']=1
    if kind=='single_time': frame['event_time_ms']=1
    assert not calibration_guard(frame,predictions)['passed']


@pytest.mark.parametrize('bad',[np.nan,np.inf,-.01,1.01])
def test_invalid_probability_is_not_calibrated(bad):
    with pytest.raises(ValueError): reliability([0,1],[bad,.5],5)


def test_reliability_zero_one_edges_and_config_validation():
    assert reliability([0,1],[0,1],5)['ece']==0
    with pytest.raises(ValueError): CalibrationGuard(min_samples=True)
    with pytest.raises(ValueError): CalibrationGuard(max_ece=float('nan'))


@pytest.fixture
def cycle(tmp_path):
    manager=Mock()
    manager.registry.read.return_value=None
    manager.health.return_value={'healthy':True,'reasons':[]}
    manager.trainer.train.return_value={'run_id':'new-run'}
    manager.start.return_value={'status':'trial'}
    with patch('learning.training.adaptive_cycle.ModelGovernance',return_value=manager):
        item=AdaptiveCycle(LearningStore(str(tmp_path/'db')), economic=replace(ECONOMIC_LEARNING, auto_train=True))
        item._data_marker=Mock(return_value='first-data')
    with patch('learning.training.adaptive_cycle.enabled',return_value=True):
        yield item,manager


def test_paper_auto_train_disabled_blocks_fit_and_enrollment(cycle):
    item, manager = cycle
    item.economic = replace(item.economic, auto_train=False)
    result = item.run(now_ms=10 * DAY)
    assert result["status"] == "blocked_auto_train_disabled"
    assert not result["promoted"] and item.latest() == result
    manager.trainer.train.assert_not_called()
    manager.start.assert_not_called()


def test_daily_fit_never_promotes_directly_or_repeats(cycle):
    item,manager=cycle
    assert item.run(now_ms=10*DAY)['status']=='challenger_started'
    assert item.run(now_ms=10*DAY+1)['daily_quota_used']
    manager.trainer.train.assert_called_once_with(promote=False)
    manager.start.assert_called_once_with('new-run')
    item._data_marker.return_value='new-data'
    item.run(now_ms=11*DAY)
    assert manager.trainer.train.call_count==2


def test_unhealthy_or_manually_stopped_cannot_start_candidate(cycle):
    item,manager=cycle
    manager.health.return_value={'healthy':False,'reasons':['stale']}
    assert item.run(now_ms=10*DAY)['status']=='blocked_data_health'
    manager.health.return_value={'healthy':True}
    manager.registry.read.return_value={'phase':'stopped'}
    assert item.run(now_ms=11*DAY)['status']=='blocked_manual_stop'
    manager.trainer.train.assert_not_called()


def test_active_trial_advances_without_fit_and_rollback_reloads(cycle):
    item,manager=cycle
    manager.registry.read.return_value={'managed':True,'phase':'monitoring'}
    manager.tick.return_value={'status':'rolled_back'}
    assert item.run(now_ms=10*DAY)['promoted']
    manager.trainer.train.assert_not_called()


def test_failed_training_keeps_active_and_durable_reason(cycle):
    item,manager=cycle
    manager.trainer.train.side_effect=OSError('missing artifact')
    result=item.run(now_ms=10*DAY)
    assert result['status']=='blocked' and not result['promoted']
    assert item.latest()==result
    manager.start.assert_not_called()


def test_interrupted_daily_claim_never_fits_again(cycle):
    item,manager=cycle
    with item.store._connect() as conn:
        conn.execute('INSERT INTO adaptive_cycles VALUES (?,?,?,?,NULL)',(item.scope,10,10*DAY,'running'))
    assert item.run(now_ms=10*DAY+1)['status']=='interrupted_or_running'
    manager.trainer.train.assert_not_called()


def test_disabled_and_no_candidate_leave_models_untouched(cycle):
    item,manager=cycle
    with patch('learning.training.adaptive_cycle.enabled',return_value=False):
        assert item.run()['status']=='disabled'
    manager.trainer.train.return_value={'status':'skipped','reason':'insufficient'}
    assert item.run(now_ms=10*DAY)['status']=='no_candidate'
    manager.start.assert_not_called()


def test_unchanged_data_and_interrupted_prior_day_do_not_refit(cycle):
    item,manager=cycle
    item.run(now_ms=10*DAY)
    assert item.run(now_ms=11*DAY)['status']=='no_new_resolved_data'
    assert manager.trainer.train.call_count==1
    with item.store._connect() as conn:
        conn.execute('INSERT INTO adaptive_cycles VALUES (?,?,?,?,NULL)',(item.scope,12,12*DAY,'running'))
    assert item.run(now_ms=13*DAY)['status']=='interrupted_prior_cycle'

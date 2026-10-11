"""Prospective calibration guard; never fit on trial/holdout labels.

Complements the existing fitted Platt calibration with reliability evidence per
captured regime. It cannot change probabilities, sizing, stops or leverage.
"""
from dataclasses import asdict, dataclass
import math
import numpy as np

VERSION = 'prospective-regime-calibration-v1'
KNOWN = frozenset({'TREND_UP','TREND_DOWN','RANGE','TRANSITION','HIGH_VOL'})


@dataclass(frozen=True)
class CalibrationGuard:
    min_samples: int = 40
    min_filled: int = 20
    min_signal_times: int = 10
    min_known_coverage: float = .9
    max_ece: float = .20
    max_brier_regression: float = .01
    max_ece_regression: float = .03
    bins: int = 5

    def __post_init__(self):
        for key,value in asdict(self).items():
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
                raise ValueError('Invalid calibration guard '+key)
        if any(type(getattr(self,k)) is not int for k in ('min_samples','min_filled','min_signal_times','bins')):
            raise ValueError('Calibration counts must be integers')
        if self.bins>20 or any(getattr(self,k)>1 for k in ('min_known_coverage','max_ece','max_brier_regression','max_ece_regression')):
            raise ValueError('Invalid calibration bounds')


def regime_name(value):
    # Feedback freezes combined regime at prediction time.
    name = (value if isinstance(value,str) else '').split('__',1)[0].split('|',1)[0].split(':',1)[0]
    return name if name in KNOWN else 'UNKNOWN'


def reliability(y, p, bins):
    y,p = np.asarray(y,dtype=float),np.asarray(p,dtype=float)
    if (y.ndim!=1 or p.shape!=y.shape or not len(y) or not np.isfinite(y).all()
            or not np.isfinite(p).all() or not np.isin(y,[0,1]).all() or np.any((p<0)|(p>1))):
        raise ValueError('Invalid calibration observations')
    buckets = np.minimum((p*bins).astype(int),bins-1)
    rows=[]
    for i in range(bins):
        mask=buckets==i
        if mask.any():
            rows.append({'bin':i,'samples':int(mask.sum()),'confidence':float(p[mask].mean()),
                         'observed_rate':float(y[mask].mean())})
    ece=sum(r['samples']*abs(r['confidence']-r['observed_rate']) for r in rows)/len(y)
    clipped=np.clip(p,1e-9,1-1e-9)
    return {'samples':len(y),'brier':float(np.mean((p-y)**2)), 'ece':float(ece),
            'log_loss':float(-np.mean(y*np.log(clipped)+(1-y)*np.log(1-clipped))), 'reliability':rows}


def calibration_guard(frame, predictions, *, config=None):
    cfg=config or CalibrationGuard()
    report={'version':VERSION,'config':asdict(cfg),'passed':False,'groups':{},'reasons':[]}
    if frame.empty or 'regime' not in frame:
        return {**report,'status':'insufficient_evidence','reasons':['missing_regime_cohort']}
    names=np.array([regime_name(x) for x in frame['regime']])
    known=names!='UNKNOWN'
    report['known_coverage']=float(known.mean())
    if report['known_coverage']<cfg.min_known_coverage:
        report['reasons'].append('insufficient_known_regime_coverage')
    for name in sorted(set(names[known])):
        mask=names==name
        group=frame.loc[mask]
        filled=group['fill_label'].to_numpy(dtype=float)==1
        result={'samples':len(group),'filled':int(filled.sum()),'passed':False}
        report['groups'][name]=result
        if (len(group)<cfg.min_samples or filled.sum()<cfg.min_filled
                or group['event_time_ms'].nunique()<cfg.min_signal_times):
            result['reason']='insufficient_regime_samples'
            report['reasons'].append(name+':insufficient_regime_samples')
            continue
        ok=True
        for head,target in (('fill','fill_label'),('profit','profit_label')):
            selector=np.ones(len(group),dtype=bool) if head=='fill' else filled
            y=group[target].to_numpy(dtype=float)[selector]
            if len(np.unique(y))<2:
                result[head]={'reason':'both_classes_required'}
                ok=False
                continue
            try:
                scores={arm:reliability(y,np.asarray(predictions[arm][head])[mask][selector],cfg.bins)
                        for arm in ('candidate','control')}
            except (KeyError,ValueError,IndexError,TypeError):
                result[head]={'reason':'invalid_calibration_observations'}
                ok=False
                continue
            candidate,control=scores['candidate'],scores['control']
            scores['passed']=(candidate['ece']<=cfg.max_ece
                and candidate['ece']<=control['ece']+cfg.max_ece_regression
                and candidate['brier']<=control['brier']+cfg.max_brier_regression)
            result[head]=scores
            ok &= scores['passed']
        result['passed']=bool(ok)
        if not ok: report['reasons'].append(name+':calibration_regression_or_uncertainty')
    report['passed']=bool(report['groups']) and not report['reasons']
    report['status']='passed' if report['passed'] else 'blocked'
    return report

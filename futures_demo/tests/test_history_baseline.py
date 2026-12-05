import base64
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch
import tempfile
from pathlib import Path

from futures_demo import history_baseline as hb


class HistoricalTests(unittest.TestCase):
    def bundle(self):
        values=[10000,10100,9900,10000,1000]
        raw=[]
        for value in values:
            encoded=value*2
            while True:
                byte=encoded&127;encoded>>=7;raw.append(byte|(128 if encoded else 0))
                if not encoded:break
        return dict(format='binance-usdm-delta-varint-v1',symbol='BTCUSDT',interval='15m',
                    interval_ms=900000,start_ms=1000,row_count=1,scales=[2]*5,
                    data_base64=base64.b64encode(bytes(raw)).decode())

    def test_lossless_transport_and_truncation(self):
        b=self.bundle()
        self.assertEqual(hb.unpack_bars(b),[[1000,Decimal(100),Decimal(101),Decimal(99),Decimal(100),Decimal(10)]])
        b['row_count']=2
        with self.assertRaises(hb.Reject):hb.unpack_bars(b)

    def test_invalid_geometry_or_schema_rejected(self):
        for key,value in [('scales',[2]*4),('interval_ms',1),('symbol','BTCUSD_PERP')]:
            b=self.bundle();b[key]=value
            with self.assertRaises(hb.Reject):hb.unpack_bars(b)

    def test_next_open_is_used_and_cost_identity_risk_caps_hold(self):
        plan=N(side='LONG',entry_low=99,entry_high=101,entry=100,stop_loss=98,
               take_profit_1=105,funding_cost_pct=.08)
        bars=[dict(event_time_ms=0,open=99.5,high=101,low=99,close=100),
              dict(event_time_ms=900000,open=100.5,high=106,low=100.4,close=105)]
        result=hb.simulation(plan,bars,[],100.)
        self.assertTrue(result['filled'])
        self.assertAlmostEqual(result['entry'],100.5*1.0002)
        self.assertLessEqual(result['estimated_stop_loss_usdt'],1.+1e-12)
        self.assertLessEqual(result['notional'],100.)
        self.assertAlmostEqual(result['gross_usdt']-result['trading_cost_usdt']-result['funding_usdt'],result['net_usdt'])
        changed=deepcopy(bars);changed[1]['open']=107
        self.assertFalse(hb.simulation(plan,changed,[],100.)['filled'])

    def test_signal_features_only_see_closed_candles_and_settled_funding(self):
        import pandas as pd
        import numpy as np
        from config import TIMEFRAMES
        stamp=1776384000000
        frames={}
        for symbol in hb.SYMBOLS:
            frames[symbol]={}
            for tf,ms in hb.FRAMES.items():
                times=np.arange(stamp-240*ms,stamp+ms,ms,dtype='int64')
                frame=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.,volume=1.),
                                   index=pd.to_datetime(times,unit='ms',utc=True))
                frames[symbol][tf]=(frame,times)
        funding={s:[dict(fundingTime=stamp-2000,fundingRate='.0001'),
                    dict(fundingTime=stamp-1000,fundingRate='.0002'),
                    dict(fundingTime=stamp+1,fundingRate='.0099')] for s in hb.SYMBOLS}
        seen=[]
        def analyze(symbol,point):
            for tf,frame in point.items():
                self.assertLessEqual(frame.index[-1].value//1000000+hb.FRAMES[tf],stamp)
            return N(last_close=100.)
        def score(symbol,ta,derivative,*args,**kw):
            seen.append(derivative.funding_rate)
            return N(actionable=False,trade_plan=None)
        with tempfile.TemporaryDirectory() as root, patch.object(hb,'START',stamp), patch.object(hb,'END',stamp+3600000), \
             patch.object(hb,'load_dataset',return_value=(frames,funding,{},{})), \
             patch('ta_engine.analyze_symbol',side_effect=analyze), \
             patch('predictor_model.MultiFactorScorer') as scorer, \
             patch('predictor_model.finalize_setup_score',side_effect=lambda value,*args:value):
            scorer.return_value.score_symbol.side_effect=score
            report=hb.run('unused',Path(root)/'baseline',budget_seconds=10)
            self.assertTrue(report['complete'])
            self.assertEqual(seen,[.0002,.0002])
            self.assertEqual(report['scans'],2)
            self.assertFalse(report['filter_adopted'])
            with patch.object(hb,'load_dataset',return_value=(frames,funding,{'changed':'data'},{})):
                with self.assertRaises(hb.Reject):
                    hb.run('unused',Path(root)/'baseline',budget_seconds=10,resume=True)

    def test_public_collector_roundtrip_and_gap_rejection(self):
        from futures_demo.collect_history import pack_bars
        rows=[[1000,'100.10','101.20','99.30','100.40','10.001'],
              [901000,'100.40','102.50','99.20','101.10','12.003']]
        packed=pack_bars('BTCUSDT','15m',rows,[])
        restored=hb.unpack_bars(packed)
        self.assertEqual(restored,[[r[0],*[Decimal(v) for v in r[1:]]] for r in rows])
        rows[1][0]+=1
        with self.assertRaises(hb.Reject):pack_bars('BTCUSDT','15m',rows,[])

    def test_public_collector_cannot_send_orders_or_signatures(self):
        from futures_demo import collect_history as collect
        for path,params in [('/fapi/v1/order',dict(symbol='BTCUSDT')),
                            ('/fapi/v1/fundingRate',dict(symbol='BTCUSDT',signature='forbidden'))]:
            with patch.object(collect.urllib.request,'build_opener') as opener:
                with self.assertRaises(hb.Reject):collect.public_get(path,**params)
                opener.assert_not_called()
        with patch.object(collect,'ORIGIN','https://evil.invalid'), patch.object(collect.urllib.request,'build_opener') as opener:
            with self.assertRaises(hb.Reject):collect.public_get('/fapi/v1/fundingRate',symbol='BTCUSDT')
            opener.assert_not_called()

    def test_no_future_confirmation_at_incomplete_window(self):
        plan=N(side='SHORT',entry_low=99,entry_high=101,entry=100,stop_loss=102,
               take_profit_1=95,funding_cost_pct=0)
        result=hb.simulation(plan,[dict(event_time_ms=0,open=99,high=101,low=99,close=100)],[],100.)
        self.assertFalse(result['filled'])
        self.assertEqual(result['result']['plan_status'],'WAIT_CONFIRMATION')


if __name__=='__main__':unittest.main()

import json
import math
import tempfile
import unittest
from types import SimpleNamespace
from datetime import date, timedelta

import numpy as np
import pandas as pd

from learning.store import LearningStore
from learning_cli import build_parser
from config import MACRO_CORRELATION
from market.macro_correlation import MacroCorrelation, SOURCES, DAY, day_end_ms, parse_daily_csv, parse_yahoo_chart, read_provider_body
from test_market_observatory import add_bar


class MacroCorrelationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(self.tmp.name+'/learning.db')
        self.macro = MacroCorrelation(self.store,'binance')
        self.asof = day_end_ms('2026-08-31')

    def tearDown(self):
        self.tmp.cleanup()

    def test_csv_fails_on_challenge_and_retains_missing_or_negative_closes(self):
        for text in ('<html>verify browser</html>','Date,Close\n','Date,Close\n2026-07-01,NaN'):
            with self.assertRaises(ValueError): parse_daily_csv(text)
        self.assertEqual(parse_daily_csv('Date,Close\n2020-04-20,-37.63\n2020-04-21,.\n'),
                         [('2020-04-20',-37.63),('2020-04-21',None)])

    def test_import_vintages_are_idempotent_and_unfinished_daily_rows_are_excluded(self):
        first = self.macro.ingest('DXY',[('2026-08-28',100),('2026-08-31',101)],observed_at_ms=self.asof)
        self.assertEqual(first['inserted'],1)
        self.assertEqual(self.macro.ingest('DXY',[('2026-08-28',100)],observed_at_ms=self.asof+1)['inserted'],0)
        self.macro.ingest('DXY',[('2026-08-28',102)],observed_at_ms=self.asof+DAY)
        with self.store._connect() as conn:
            old = conn.execute('SELECT close FROM macro_daily_vintages WHERE observed_at_ms<=?',(self.asof,)).fetchall()
            all_rows = conn.execute('SELECT close FROM macro_daily_vintages').fetchall()
        self.assertEqual([r[0] for r in old],[100])
        self.assertEqual(len(all_rows),2)

    def test_no_correlation_before_prices_were_observed(self):
        dates = pd.bdate_range('2026-03-01',periods=100)
        rows = [(d.date().isoformat(),100+math.sin(i/3)+i) for i,d in enumerate(dates)]
        self.macro.ingest('DXY',rows,observed_at_ms=self.asof)
        for day,p in rows:
            add_bar(self.store,day_end_ms(day)-DAY,p,tf='1d',ingested=self.asof-1)
        before = self.macro.run(coins=('BTC/USDT',),as_of_ms=self.asof-1)
        after = self.macro.run(coins=('BTC/USDT',),as_of_ms=self.asof)
        self.assertEqual(before['status'],'no_data')
        self.assertEqual(len(after['measurements']),2)
        self.assertAlmostEqual(after['measurements'][0]['correlation'],1)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT MIN(available_at_ms) FROM macro_correlations').fetchone()[0],self.asof)

    def test_weekends_use_matching_return_endpoints_and_missing_crypto_is_not_filled(self):
        rows = [dict(session_date=d,close=p) for d,p in
                [('2026-08-27',100),('2026-08-28',110),('2026-08-31',121)]]
        crypto = {'2026-08-27':100,'2026-08-28':110,'2026-08-29':900,'2026-08-30':1,'2026-08-31':121}
        result = self.macro.rolling(rows,crypto,30)
        self.assertEqual(result[-1]['pairs'],2)
        self.assertEqual([r['period_end'] for r in result],['2026-08-28','2026-08-31'])
        del crypto['2026-08-28']
        self.assertEqual(self.macro.rolling(rows,crypto,30),[])

    def test_current_download_cannot_change_past_window_and_constant_prices_are_unscored(self):
        dates = [d.date().isoformat() for d in pd.bdate_range('2026-02-01',periods=110)]
        rows = [dict(session_date=d,close=100+i+math.sin(i)) for i,d in enumerate(dates)]
        crypto = {r['session_date']:r['close'] for r in rows}
        initial = self.macro.rolling(rows[:80],crypto,90)
        extended = self.macro.rolling(rows,crypto,90)
        self.assertEqual(initial,extended[:len(initial)])
        flat = self.macro.rolling([dict(r,close=100) for r in rows],crypto,30)
        self.assertIsNone(flat[-1]['correlation'])

    def test_crypto_daily_excludes_unclosed_late_ingest_and_incomplete_hourly_days(self):
        day = day_end_ms('2026-08-28')-DAY
        for i in range(24): add_bar(self.store,day+i*3600000,100+i,ingested=self.asof-1)
        add_bar(self.store,day+DAY,900,tf='1d',ingested=self.asof+1)
        add_bar(self.store,self.asof,800,tf='1d',ingested=1)
        daily = self.macro.crypto_daily('BTC/USDT',self.asof)
        self.assertEqual(daily,{'2026-08-28':123})
        with self.store._connect() as conn:
            conn.execute('DELETE FROM bars WHERE event_time_ms=? AND timeframe=?',(day+3600000,'1h'))
        self.assertEqual(self.macro.crypto_daily('BTC/USDT',self.asof),{})

    def test_provider_identity_and_timezone_are_checked(self):
        result = {'meta':{'symbol':'DX-Y.NYB','exchangeTimezoneName':'America/New_York'},
                  'timestamp':[day_end_ms('2026-08-27')//1000+2*3600],
                  'indicators':{'quote':[{'close':[100]}]}}
        payload = {'chart':{'result':[result]}}
        self.assertEqual(parse_yahoo_chart(payload,SOURCES['DXY']),[('2026-08-27',100)])
        result['meta']['symbol'] = 'UUP'
        with self.assertRaises(ValueError): parse_yahoo_chart(payload,SOURCES['DXY'])

    def test_cli_and_coin_bound(self):
        self.assertEqual(build_parser().parse_args(['macro-correlation-status','--latest']).latest,True)
        with self.assertRaises(ValueError): self.macro.run(coins=('DOGE/USDT',))

    def test_run_uses_configured_universe_not_a_fixed_constant(self):
        # Trước mục 2.1, universe coin hardcode module-level (COINS); giờ
        # phải đọc từ config truyền vào constructor - test 1 universe KHÁC
        # mặc định (bỏ BTC/USDT) để chắc chắn không còn tham chiếu hardcode.
        from dataclasses import replace
        custom = replace(MACRO_CORRELATION, coins=('ETH/USDT','SOL/USDT'))
        macro = MacroCorrelation(self.store,'binance',config=custom)
        with self.assertRaises(ValueError):
            macro.run(coins=('BTC/USDT',))  # BTC/USDT không còn trong universe đã cấu hình
        report = macro.run(coins=('ETH/USDT',),as_of_ms=self.asof)
        self.assertIn(report['status'],('no_data','measured'))

    def test_independent_sign_stability_and_source_scopes(self):
        dates = [d.date().isoformat() for d in pd.bdate_range('2025-10-01',periods=210)]
        x = np.array([math.sin(i*.71)*.02 for i in range(len(dates))])
        macro = 100*np.exp(np.cumsum(x))
        crypto = 100*np.exp(np.cumsum(x*np.where(np.arange(len(dates))<100,1,-1)))
        self.macro.ingest('XAUUSD',list(zip(dates,macro.tolist())),observed_at_ms=self.asof)
        for d,p in zip(dates,crypto): add_bar(self.store,day_end_ms(d)-DAY,float(p),tf='1d')
        report = self.macro.run(coins=('BTC/USDT',),as_of_ms=self.asof)
        short = next(r for r in report['measurements'] if r['window_days']==30)
        self.assertGreaterEqual(short['sign_changes'],1)
        self.assertEqual(short['stability_status'],'measured')
        self.assertEqual(set(report['missing_assets']),{'WTI','DXY'})
        self.assertTrue(self.macro.status()['shadow_only'])


class MacroDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_chunked_download_is_read_to_eof_and_size_limited(self):
        async def chunks(_size):
            for value in (b'Date,Close\n2026-',b'08-27,100\n'):
                yield value
        response = SimpleNamespace(content=SimpleNamespace(iter_chunked=chunks))
        self.assertEqual(parse_daily_csv(await read_provider_body(response)),[('2026-08-27',100)])
        async def oversized(_size):
            yield b' '*2_000_001
            yield b' '*2_000_001
        response.content.iter_chunked = oversized
        with self.assertRaises(ValueError): await read_provider_body(response)


class MacroCorrelationConfigTests(unittest.TestCase):
    """MACRO_CORRELATION.validate() - mục 2.1 Phase 2. Giá trị mặc định đã
    được xác nhận khớp hành vi cũ (COINS/nguồn/ngưỡng cũ) qua toàn bộ test
    phía trên; ở đây chỉ test các ràng buộc validate() mới."""

    def test_defaults_are_valid(self):
        MACRO_CORRELATION.validate()

    def test_short_window_must_be_smaller_than_long_window(self):
        from dataclasses import replace
        with self.assertRaises(ValueError):
            replace(MACRO_CORRELATION, short_window_days=90, long_window_days=30).validate()

    def test_lookback_must_cover_long_window(self):
        from dataclasses import replace
        with self.assertRaises(ValueError):
            replace(MACRO_CORRELATION, lookback_days=10).validate()

    def test_coins_cannot_exceed_five_or_contain_duplicates(self):
        from dataclasses import replace
        with self.assertRaises(ValueError):
            replace(MACRO_CORRELATION, coins=('BTC/USDT','ETH/USDT','BNB/USDT','SOL/USDT','XRP/USDT','DOT/USDT')).validate()
        with self.assertRaises(ValueError):
            replace(MACRO_CORRELATION, coins=('BTC/USDT','BTC/USDT')).validate()


if __name__=='__main__': unittest.main()

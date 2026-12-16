import tempfile
import unittest
from contextlib import asynccontextmanager
from unittest import mock

from data_collector import DataCollector
from learning.capture.market_observatory import MarketObservatory
from learning.store import LearningStore

HOUR = 3600000
T = 1788782400000 // HOUR * HOUR


def candle(t=T, price=100, **kw):
    return dict(symbol='BTC/USDT',timeframe='1h',event_time_ms=t,open=price,
                high=price+2,low=price-2,close=price,volume=10,
                observed_at_ms=t+1000,closed=False,source='collector_ws',**kw)


def add_bar(store,t,close=100,tf='1h',symbol='BTC/USDT',exchange='binance',ingested=1):
    with store._connect() as conn:
        conn.execute('INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)',
                     (exchange,symbol,tf,t,close,close+1,close-1,close,10,ingested))


class MarketObservatoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(self.tmp.name+'/learning.db')
        self.observer = MarketObservatory(self.store)
        self.setup = dict(paper_trade_id='trade',exchange='binance',symbol='BTC/USDT:USDT',
            timeframe='1h',side='LONG',entry_price=100,active_stop=98,take_profit_1=104,take_profit_2=108)
        self.board = {'positions':[self.setup],'waiting':[]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_forming_candles_are_isolated_from_learning_and_old_updates_cannot_rewind(self):
        self.observer.write_candles('binance',[candle()])
        old = candle(price=90)
        old['observed_at_ms'] -= 1
        self.observer.write_candles('binance',[old])
        chart = self.observer.chart(self.board,'trade',T+2000)
        self.assertEqual(chart['candles'][0]['close'],100)
        self.assertFalse(chart['candle_stale'])
        self.assertEqual([r['label'] for r in chart['levels']],['Entry','SL','TP1','TP2'])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0],0)
        self.assertTrue(self.observer.chart(self.board,'trade',T+20000)['candle_stale'])

    def test_closed_quality_bars_override_display_and_future_bar_is_not_visible(self):
        display = candle(t=T-HOUR,price=90)
        self.observer.write_candles('binance',[display,candle(t=T+HOUR,price=999)])
        add_bar(self.store,T-HOUR,110,symbol='BTC/USDT:USDT')
        add_bar(self.store,T,500)  # an unfinished bar must not leak from the closed-bar table
        chart = self.observer.chart(self.board,'trade',T+2000)
        self.assertEqual(len(chart['candles']),1)
        self.assertEqual(chart['candles'][0]['close'],110)
        self.assertTrue(chart['candles'][0]['closed'])

    def test_closed_candle_cannot_be_reopened_and_bad_ohlc_rejected(self):
        closed = candle()
        closed['closed'] = True
        self.observer.write_candles('binance',[closed])
        reopened = candle(price=90)
        reopened['observed_at_ms'] += 1000
        invalid = candle(t=T+HOUR)
        invalid['high'] = 1
        self.observer.write_candles('binance',[reopened,invalid])
        with self.store._connect() as conn:
            rows = conn.execute('SELECT * FROM display_candles').fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['close'],100)
        self.assertEqual(rows[0]['closed'],1)

    def test_setup_close_and_exchange_scope_do_not_show_other_market(self):
        self.observer.write_candles('binance',[candle()])
        self.assertEqual(self.observer.chart(self.board,'closed',T)['candles'],[])
        self.setup['exchange'] = 'bybit'
        self.assertEqual(self.observer.chart(self.board,'trade',T)['candles'],[])

    def test_benchmark_uses_shared_anchor_closed_btc_only_and_equal_capital(self):
        account = dict(enabled=True,account_id='a',started_at_ms=T-HOUR,initial_balance_usdt=100)
        with self.store._connect() as conn:
            conn.executemany('INSERT INTO display_equity VALUES (?,?,?)',
                             [('a',T,100),('a',T+HOUR,110),('a',T+2*HOUR,105)])
        add_bar(self.store,T-HOUR,100)
        add_bar(self.store,T,120)
        add_bar(self.store,T+HOUR,130)
        add_bar(self.store,T+2*HOUR,9999)
        result = self.observer.benchmark(account,'binance',T+2*HOUR+1)
        self.assertEqual(result['system_kind'],'observed_equity')
        self.assertAlmostEqual(result['excess_percentage_points'],-25)
        self.assertEqual(result['points'][0]['system_pct'],0)
        self.assertEqual(result['points'][0]['btc_pct'],0)
        self.assertEqual(result['points'][-1]['btc_price'],130)

    def test_benchmark_does_not_pair_missing_or_stale_btc_prices(self):
        account = dict(enabled=True,account_id='a')
        with self.store._connect() as conn:
            conn.executemany('INSERT INTO display_equity VALUES (?,?,?)',[('a',T,100),('a',T+8*HOUR,110)])
        add_bar(self.store,T-HOUR,100)
        add_bar(self.store,T,120)
        self.assertEqual(self.observer.benchmark(account,'binance',T+8*HOUR)['status'],'insufficient_data')

    def test_equity_observations_require_fresh_marks_and_do_not_duplicate_a_minute(self):
        board = {'portfolio':dict(enabled=True,account_id='a',equity_usdt=100),
                 'positions':[{'mark_live':False}],'generated_at_ms':T}
        self.observer.observe_equity(board)
        board['positions'][0]['mark_live'] = True
        self.observer.observe_equity(board)
        board['generated_at_ms'] += 1000
        self.observer.observe_equity(board)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM display_equity').fetchone()[0],1)

    def test_stream_parser_rejects_wrong_contract_old_event_and_invalid_prices(self):
        payload = dict(e='kline',s='BTCUSDT',E=T+1000,k=dict(t=T,i='1h',o='100',h='102',l='99',c='101',v='3',x=False))
        watched = {('BTC/USDT','1h')}
        self.assertEqual(DataCollector.parse_display_candle(payload,watched,T+2000)['close'],101)
        self.assertIsNone(DataCollector.parse_display_candle(payload,{('ETH/USDT','1h')},T+2000))
        self.assertIsNone(DataCollector.parse_display_candle(payload,watched,T+30000))
        payload['k']['c'] = 'NaN'
        self.assertIsNone(DataCollector.parse_display_candle(payload,watched,T+2000))


if __name__=='__main__':
    unittest.main()


class CollectorCandleTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_rest_history_cannot_claim_a_later_timestamp_than_request_start(self):
        collector = object.__new__(DataCollector)
        collector.get_server_time_ms = mock.AsyncMock(side_effect=[T+1000,T+10000])
        collector.exchange = mock.Mock()
        collector.exchange.fetch_ohlcv = mock.AsyncMock(return_value=[[T,100,103,99,102,10]])
        @asynccontextmanager
        async def limiter():
            yield
        collector._limiter = limiter()
        rows = await collector.fetch_display_history('BTC/USDT','1h')
        self.assertEqual(rows[0]['observed_at_ms'],T+1000)
        self.assertFalse(rows[0]['closed'])
        self.assertEqual(collector.get_server_time_ms.await_count,1)

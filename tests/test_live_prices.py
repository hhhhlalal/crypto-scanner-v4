import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import test_learning_pipeline as fixtures
from app_dashboard.service import DashboardService
from config import LIVE_PRICES
from learning.store import LearningStore
from market.live_prices import LivePriceService, PriceStore, contract_id, parse_quote, price_snapshot


class PriceTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.PaperTradeTrackerTests()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.tracker, self.store = self.fx.tracker, self.fx.store
        self.prices = PriceStore(self.store)
        self.start, self.iv = self.fx.start_ms, self.fx.interval_ms
        self.now = self.start+100*self.iv
        score = self.fx._score('BTC/USDT:USDT','LONG')
        self.tracker.register_setups(exchange='binance',setups=[score],
            ta_by_symbol={score.symbol:SimpleNamespace(as_of_ms=self.start,atr_primary=1)},strategy_version='strategy')

    def quote(self, price=101, stamp=None, source='mark_ws'):
        return {'contract':'BTCUSDT','price':price,'event_ms':self.now if stamp is None else stamp,
                'received_ms':self.now,'source':source}

    def write(self, quote, exchange='binance'):
        self.prices.write(exchange,[quote],{'mode':'streaming','updated_at_ms':self.now})

    def test_contract_scope_does_not_mix_spot_delivery_inverse_or_other_exchange(self):
        self.assertEqual(contract_id('binance','BTC/USDT'),'BTCUSDT')
        self.assertEqual(contract_id('binanceusdm','BTC/USDT:USDT'),'BTCUSDT')
        for exchange,symbol in [('bybit','BTC/USDT'),('binance','BTC/USD:BTC'),
                                ('binance','BTC/USDT:USDT-260925'),('binance','BTCUSDT')]:
            self.assertIsNone(contract_id(exchange,symbol))
        self.write(self.quote(),exchange='bybit')
        item = self.tracker.active_board(now_ms=self.now)['waiting'][0]
        self.assertNotEqual(item['mark_source'],'mark_ws')

    def test_payload_validation_preserves_exchange_event_time_and_rejects_replay(self):
        payload = {'e':'markPriceUpdate','s':'BTCUSDT','E':self.now-1000,'p':'102.4','st':1}
        result = parse_quote({'stream':'btcusdt@markPrice@1s','data':payload},{'BTCUSDT'},self.now)
        self.assertEqual(result['event_ms'],self.now-1000)
        self.assertEqual(result['received_ms'],self.now)
        for change in ({'st':2},{'s':'ETHUSDT'},{'p':'nan'},{'p':0},{'p':'inf'},
                       {'E':self.now+3000},{'E':self.now-16000},{'e':'aggTrade'}):
            self.assertIsNone(parse_quote({**payload,**change},{'BTCUSDT'},self.now))
        rest = {'symbol':'BTCUSDT','markPrice':'103','time':self.now-2000}
        self.assertEqual(parse_quote(rest,{'BTCUSDT'},self.now,source='mark_rest')['source'],'mark_rest')
        self.assertIsNone(parse_quote({**rest,'time':self.now-60000},{'BTCUSDT'},self.now,source='mark_rest'))

    def test_waiting_and_repair_symbols_are_watched_and_old_quotes_never_renew_freshness(self):
        self.assertEqual(self.prices.watchlist('binance'),{'BTCUSDT'})
        self.tracker.update_active(now_ms=self.now)
        self.assertEqual(self.prices.watchlist('binance'),{'BTCUSDT'})
        self.write(self.quote())
        self.write(self.quote(90,self.now-1000,'mark_rest'))
        self.write({**self.quote(95),'received_ms':self.now+99999})
        quote = price_snapshot(self.store)[0][('binance','BTCUSDT')]
        self.assertEqual(quote['price'],101)
        self.assertEqual(quote['received_ms'],self.now)
        self.assertTrue(self.tracker.active_board(now_ms=self.now+1000)['waiting'][0]['mark_live'])
        stale = self.tracker.active_board(now_ms=self.now+16000)['waiting'][0]
        self.assertTrue(stale['mark_stale'])
        self.assertFalse(stale['mark_live'])

    def test_price_updates_move_pnl_without_resolving_gap_or_mutating_account(self):
        self.store.append_bars('binance','BTC/USDT:USDT','1h',fixtures._frame(self.start,[[99.5,101,99,100.5,10]]))
        self.tracker.update_active(now_ms=self.now)
        with self.store._connect() as conn:
            before = dict(conn.execute('SELECT * FROM paper_trades').fetchone())
            ledger = conn.execute('SELECT COUNT(*) FROM paper_portfolio_events').fetchone()[0]
        with mock.patch('learning.paper_portfolio._now_ms',return_value=self.now):
            self.write(self.quote(101))
            first = self.tracker.active_board(now_ms=self.now)
            self.write(self.quote(103,self.now+1000))
            self.tracker.refresh_live_marks({'BTC/USDT':SimpleNamespace(mark_price=70,as_of_ms=self.now-1000)})
            second = self.tracker.active_board(now_ms=self.now+1000)
        a,b = first['positions'][0],second['positions'][0]
        self.assertEqual(b['mark_price'],103)
        self.assertGreater(b['pnl_pct'],a['pnl_pct'])
        self.assertGreater(b['account_unrealized_pnl_usdt'],a['account_unrealized_pnl_usdt'])
        self.assertGreater(second['portfolio']['equity_usdt'],first['portfolio']['equity_usdt'])
        with self.store._connect() as conn:
            after = dict(conn.execute('SELECT * FROM paper_trades').fetchone())
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM paper_portfolio_events').fetchone()[0],ledger)
        for key in ('status','fill_time_ms','exit_time_ms','net_r','data_gap_expected_ms'):
            self.assertEqual(after[key],before[key])

    def test_fast_endpoint_avoids_training_history_and_full_dashboard_cache(self):
        service = DashboardService(self.store.database_path,tracker_config=self.tracker.config)
        with mock.patch.object(service,'learning_summary',side_effect=AssertionError('training queried')), \
             mock.patch.object(service,'account_history',side_effect=AssertionError('history queried')):
            result = service.live_board()
        self.assertTrue(result['read_only'])
        self.assertEqual(result['refresh_seconds'],1)
        self.assertNotIn('learning',result)
        self.assertEqual(result['board']['recent_events'],[])


class LivePriceAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stream_loop_subscribes_only_watchlist_and_recovers_disconnect(self):
        import aiohttp
        from contextlib import asynccontextmanager
        with tempfile.TemporaryDirectory() as folder:
            store = LearningStore(folder+'/prices.db')
            service = LivePriceService(store,SimpleNamespace(),exchange=SimpleNamespace(exchange_id='binance',testnet=False))
            service.watched = {'BTCUSDT'}
            stop = asyncio.Event()
            now = 1800000000000
            messages = [SimpleNamespace(type=aiohttp.WSMsgType.TEXT,data='{"result":null,"id":"initial"}'),
                SimpleNamespace(type=aiohttp.WSMsgType.TEXT,data='{"data":{"e":"markPriceUpdate","s":"BTCUSDT","p":"100","E":1800000000000}}'),
                SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)]
            socket = SimpleNamespace(send_json=mock.AsyncMock(),receive=mock.AsyncMock(side_effect=messages))
            @asynccontextmanager
            async def connect(*args,**kwargs):
                yield socket
            session = SimpleNamespace(ws_connect=mock.Mock(side_effect=connect))
            async def finish(_stop,seconds):
                self.assertLessEqual(seconds,30)
                stop.set()
            with mock.patch('market.live_prices.now_ms',return_value=now), mock.patch.object(service,'_wait',side_effect=finish):
                await service._stream(stop,session)
            self.assertEqual(socket.send_json.await_args.args[0]['params'],['btcusdt@markPrice@1s'])
            self.assertIn('/market/stream',session.ws_connect.call_args.args[0])
            self.assertEqual(service.pending['BTCUSDT']['price'],100)
            self.assertEqual(service.reconnects,1)

    async def test_rest_fallback_keeps_real_timestamp_and_rejects_cached_prices(self):
        with tempfile.TemporaryDirectory() as folder:
            now = 1800000000000
            collector = SimpleNamespace(fetch_live_mark_prices=mock.AsyncMock(return_value=[
                {'symbol':'BTCUSDT','markPrice':'101','time':now-1000},
                {'symbol':'ETHUSDT','markPrice':'102','time':now-90000}]))
            service = LivePriceService(LearningStore(folder+'/prices.db'),collector,
                exchange=SimpleNamespace(exchange_id='binance',testnet=False))
            service.watched = {'BTCUSDT','ETHUSDT'}
            stop = asyncio.Event()
            async def finish(*args): stop.set()
            with mock.patch('market.live_prices.now_ms',return_value=now), mock.patch.object(service,'_wait',side_effect=finish):
                await service._rest(stop)
            self.assertEqual(set(service.pending),{'BTCUSDT'})
            self.assertEqual(service.pending['BTCUSDT']['event_ms'],now-1000)
            self.assertEqual(service.pending['BTCUSDT']['source'],'mark_rest')

    async def test_worker_batches_while_scan_waits_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as folder:
            store = LearningStore(folder+'/prices.db')
            collector = SimpleNamespace(fetch_live_mark_prices=mock.AsyncMock(return_value=[]))
            service = LivePriceService(store,collector,exchange=SimpleNamespace(exchange_id='binance',testnet=False))
            service.prices.watchlist = mock.Mock(return_value={'BTCUSDT'})
            stop = asyncio.Event()
            async def socket(_stop, session):
                while not _stop.is_set():
                    import time
                    service.accept({'e':'markPriceUpdate','s':'BTCUSDT','E':int(time.time()*1000),'p':'101','st':1},'mark_ws')
                    await asyncio.sleep(.05)
            with mock.patch.object(service,'_stream',side_effect=socket), mock.patch.object(service.prices,'write',wraps=service.prices.write) as writes:
                task = asyncio.create_task(service.run(stop))
                # Represents network/training work in a simultaneous full scan.
                await asyncio.sleep(2.15)
                stop.set()
                await asyncio.wait_for(task,1)
            self.assertGreaterEqual(writes.call_count,2)
            self.assertEqual(price_snapshot(store)[0][('binance','BTCUSDT')]['price'],101)

    async def test_testnet_never_receives_production_quotes(self):
        with tempfile.TemporaryDirectory() as folder:
            store = LearningStore(folder+'/prices.db')
            collector = SimpleNamespace(fetch_live_mark_prices=mock.AsyncMock())
            service = LivePriceService(store,collector,exchange=SimpleNamespace(exchange_id='binance',testnet=True))
            await service.run(asyncio.Event())
            collector.fetch_live_mark_prices.assert_not_called()
            self.assertEqual(price_snapshot(store)[1][0]['mode'],'unsupported_market')

    async def test_live_price_service_publishes_event_to_bus(self):
        import time
        from core.event_bus import EventBus
        bus = EventBus()
        events_received = []
        bus.subscribe("price.tick", lambda e: events_received.append(e))

        with tempfile.TemporaryDirectory() as folder:
            store = LearningStore(folder + "/prices.db")
            service = LivePriceService(
                store,
                SimpleNamespace(),
                exchange=SimpleNamespace(exchange_id="binance", testnet=False),
                event_bus=bus,
            )
            service.watched = {"BTCUSDT"}
            now = int(time.time() * 1000)
            service.accept(
                {"e": "markPriceUpdate", "s": "BTCUSDT", "E": now, "p": "68500.5", "st": 1},
                "mark_ws",
            )
            await asyncio.sleep(0.02)

            self.assertEqual(len(events_received), 1)
            evt = events_received[0]
            self.assertEqual(evt.type, "price.tick")
            self.assertEqual(evt.payload["contract"], "BTCUSDT")
            self.assertEqual(evt.payload["symbol"], "BTC/USDT")
            self.assertEqual(evt.payload["price"], 68500.5)

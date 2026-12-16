"""P4: missingness, provenance, contract identity and recoverable retention."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pandas as pd
import pytest

from data_collector.candles import get_fresh_cached_ohlcv
from data_collector.derivatives import fetch_tickers_snapshot, fetch_binance_funding_snapshot
from data_collector.models import SymbolMarketData
from config import DATA_QUALITY
from learning.tracking.live_matching import universe_mark_map
from learning.sources.archive import create_archive, verify_archive
from learning.storage.data_quality import calculate_psi, feature_drift_alerts
from learning.sources.dataset_identity import setup_identity
from learning.feature_schema import (FEATURE_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION,
    finite_feature, schema_metadata, validate_schema, model_matrix)
from learning.store import LearningStore
from scoring.ml_predictor import MLTrendPredictor
import test_single_entry_execution as fixtures
from test_p2_risk_execution import insert_market


@pytest.fixture
def fx():
    case = fixtures.SingleEntryExecutionTests()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


@pytest.mark.parametrize('offset', [0, 899999, 900000])
def test_cache_cannot_supply_unclosed_or_future_bar(offset):
    stamp = 1700000000000
    frame = pd.DataFrame({'close': [100]}, index=pd.to_datetime([stamp], unit='ms', utc=True))
    collector = SimpleNamespace(_ohlcv_cache={('BTC/USDT', '15m'): frame})
    assert get_fresh_cached_ohlcv(collector, 'BTC/USDT', '15m', stamp+offset) is None
    assert get_fresh_cached_ohlcv(collector, 'BTC/USDT', '15m',
        stamp+900000+DATA_QUALITY.candle_close_grace_ms) is frame


def test_failed_refresh_never_renews_stale_cache():
    async def check():
        cached = {'BTC/USDT': {'last': 100}}
        collector = SimpleNamespace(_latest_tickers=cached, _latest_tickers_at=10,
            _funding_snapshot_cache=cached, _funding_snapshot_cache_at=10,
            _limiter=asyncio.Semaphore(1), exchange=SimpleNamespace(fetch_tickers=Mock()),
            _exchange_call=AsyncMock(side_effect=OSError('offline')),
            _get_session=AsyncMock(side_effect=OSError('offline')))
        with patch('data_collector.derivatives.time.monotonic', return_value=100000):
            assert await fetch_tickers_snapshot(collector) == {}
            assert await fetch_binance_funding_snapshot(collector) == {}
        assert collector._latest_tickers_at == collector._funding_snapshot_cache_at == 10
        with patch('data_collector.derivatives.time.monotonic', return_value=11):
            assert await fetch_tickers_snapshot(collector) is cached
            assert await fetch_binance_funding_snapshot(collector) is cached
    asyncio.run(check())


def test_marks_retain_source_time_and_require_provenance():
    bundle = SymbolMarketData('BTC/USDT', as_of_ms=1900000000000,
        mark_price=100, mark_price_source_ms=1800000000000)
    assert universe_mark_map({'BTC/USDT': bundle})['BTC/USDT']['time_ms'] == 1800000000000
    bundle.mark_price_source_ms = None
    assert universe_mark_map({'BTC/USDT': bundle}) == {}
    bundle.last_price, bundle.last_price_source_ms = 101, 1700000000000
    assert universe_mark_map({'BTC/USDT': bundle})['BTC/USDT']['time_ms'] == 1700000000000


@pytest.mark.parametrize('bad', [None, True, 'bad', float('inf'), float('nan')])
def test_missing_values_are_not_real_zero(bad):
    assert finite_feature(bad) is None
    assert finite_feature(0) == 0


def test_feature_contract_rejects_tampering_and_preserves_legacy():
    metadata = schema_metadata(['rsi_1h'])
    assert validate_schema(metadata) == FEATURE_SCHEMA_VERSION
    assert np.isnan(model_matrix([[None]], metadata)[0, 0])
    assert model_matrix([[None]], {})[0, 0] == 0
    for key, value in [('feature_schema_hash', 'bad'), ('missing_policy', 'zero'),
                       ('feature_schema_version', 'future'), ('feature_order', ['adx_1h'])]:
        with pytest.raises(ValueError):
            validate_schema({**metadata, key: value})


def test_predictor_uses_model_missingness_contract(tmp_path):
    predictor = MLTrendPredictor(str(tmp_path/'absent.txt'))
    predictor.model = Mock()
    predictor.model.predict.return_value = np.array([.6])
    predictor.feature_order = ['rsi_1h', 'adx_1h']
    predictor.metadata = schema_metadata(predictor.feature_order)
    assert predictor.predict_proba({'rsi_1h': None, 'adx_1h': 0}) is not None
    matrix = predictor.model.predict.call_args.args[0]
    assert np.isnan(matrix[0, 0]) and matrix[0, 1] == 0
    predictor.metadata = {}
    predictor.predict_proba({'rsi_1h': None, 'adx_1h': 0})
    np.testing.assert_array_equal(predictor.model.predict.call_args.args[0], [[0, 0]])


def add_signal(store, exchange='binance'):
    store.upsert_signal_sample(exchange=exchange, symbol='BTC/USDT', timeframe='1h',
        event_time_ms=1700000000000, strategy_version='p4',
        features={'trend_score': 0, 'rsi_1h': None, 'adx_1h': True},
        total_score=50, verdict='test', current_price=100, atr=1)
    with store._connect() as conn:
        conn.execute("UPDATE signal_samples SET label_status='RESOLVED',label=1")


def test_dataset_preserves_missing_schema_and_venue(tmp_path):
    store = LearningStore(str(tmp_path/'data.db'))
    add_signal(store)
    add_signal(store, 'bybit')
    with store._connect() as conn:
        row = conn.execute("SELECT * FROM signal_samples WHERE exchange='binance'").fetchone()
        assert row['feature_schema_version'] == FEATURE_SCHEMA_VERSION
        assert 'rsi_1h' in json.loads(row['feature_missing_json'])
        conn.execute("UPDATE signal_samples SET feature_schema_version=NULL WHERE exchange='bybit'")
    frame = store.load_training_frame(['trend_score', 'rsi_1h', 'adx_1h'])
    assert set(frame.exchange) == {'binance', 'bybit'}
    assert set(frame.timeframe) == {'1h'}
    assert set(frame.feature_schema_version) == {FEATURE_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION}
    assert frame.trend_score.eq(0).all()
    assert frame[['rsi_1h', 'adx_1h']].isna().all().all()


def test_psi_detects_constant_and_missingness_shift():
    assert calculate_psi([1, 1], [1, 1]) == 0
    assert calculate_psi([1, 1], [2, 2]) > .25
    assert calculate_psi([1, 1], [np.nan, np.nan]) > .25
    assert calculate_psi([np.nan], [1]) > .25
    assert calculate_psi([np.nan], [np.nan]) == 0
    assert np.isnan(calculate_psi([], [1]))
    reference = pd.DataFrame({'x': [1., 1.]})
    assert feature_drift_alerts(reference, pd.DataFrame({'x': [None, None]}))
    assert feature_drift_alerts(reference.iloc[:0], reference)


@pytest.mark.parametrize('buckets', [True, 1, 2.5, 101])
def test_psi_rejects_invalid_buckets(buckets):
    with pytest.raises(ValueError):
        calculate_psi([1], [2], buckets)


def test_setup_identity_is_contract_scoped():
    row = dict(exchange='binance', symbol='BTC/USDT', timeframe='1h', side='LONG', event_time_ms=1)
    assert setup_identity(row) == setup_identity({**row, 'exchange': 'binanceusdm', 'symbol': 'btc/usdt:USDT'})
    assert setup_identity(row) != setup_identity({**row, 'exchange': 'bybit'})
    assert setup_identity(row) != setup_identity({**row, 'timeframe': '5m'})


def test_holdout_deduplication_respects_venue():
    from test_learning_efficacy import holdout_fixture
    from learning.learning_efficacy import paper_holdout
    from learning.economic_learning import ECONOMIC_FEATURE_ORDER
    frame = holdout_fixture(10)
    frame['exchange'], frame['timeframe'] = 'binance', '1h'
    other = frame.assign(exchange='bybit')
    now = int(frame.label_available_at_ms.max())+1000
    cohort, info = paper_holdout(pd.concat([frame, other], ignore_index=True), ECONOMIC_FEATURE_ORDER, now_ms=now)
    assert len(cohort) == 20 and info['status'] == 'ok'
    alias = frame.assign(exchange='binanceusdm', symbol='coin/usdt:USDT')
    cohort, info = paper_holdout(pd.concat([frame, alias], ignore_index=True), ECONOMIC_FEATURE_ORDER, now_ms=now)
    assert info['status'] == 'invalid_paper_holdout'


def test_active_learning_deduplication_respects_venue():
    from test_active_learning import ActiveTrainingTests
    fixture = ActiveTrainingTests()
    fixture.setUp()
    try:
        fixture.train = fixture.train.copy()
        fixture.frame['exchange'] = fixture.train['exchange'] = 'bybit'
        fixture.frame['timeframe'] = fixture.train['timeframe'] = '1h'
        fixture.insert(n=1, symbol='BASE/USDT', snapshot_changes={'plan': {'timeframe': '1h'}})
        assert fixture.augment()[1]['added_samples'] == 1
        fixture.frame['exchange'] = 'binance'
        assert fixture.augment()[1]['excluded']['duplicate_setup'] == 1
    finally:
        fixture.doCleanups()


def test_archive_includes_wal_and_detects_value_tampering(tmp_path):
    source = tmp_path/'source.db'
    conn = sqlite3.connect(source)
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('CREATE TABLE evidence(value INTEGER)')
        conn.execute('INSERT INTO evidence VALUES (42)')
        conn.commit()
        result = create_archive(source, tmp_path/'archives')
        assert result['row_counts']['evidence'] == 1
        directory = Path(result['directory'])
        assert verify_archive(directory)['verified']
        with sqlite3.connect(directory/'snapshot.db') as copy:
            assert copy.execute('SELECT value FROM evidence').fetchone()[0] == 42
            copy.execute('UPDATE evidence SET value=99')
        with pytest.raises(ValueError, match='checksum'):
            verify_archive(directory)
        assert conn.execute('SELECT value FROM evidence').fetchone()[0] == 42
    finally:
        conn.close()


def seed_retention(fx):
    with fx.store._connect() as conn:
        insert_market(conn, 'ETH/USDT', fx.stamp-86400000)


def test_retention_archives_before_delete_and_keeps_ledger(fx):
    seed_retention(fx)
    with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
        result = fx.store.vacuum_old_data(30, archive_root=Path(fx.tmp.name)/'archives')
    assert result['bars'] == 1
    archive = json.loads(fx.store.get_metadata('last_retention_archive'))
    assert verify_archive(archive['directory'])['row_counts']['bars'] == 1
    with fx.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0] == 1


def test_failed_archive_rolls_back_retention(fx):
    seed_retention(fx)
    with patch('learning.sources.archive.create_archive', side_effect=OSError('disk full')):
        with pytest.raises(OSError):
            fx.store.vacuum_old_data(30)
    with fx.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1
    assert fx.store.get_metadata('last_retention_archive') is None


def test_archive_rejects_unhashed_sidecars(tmp_path):
    source = tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE evidence(value INTEGER)')
    result = create_archive(source, tmp_path/'archives')
    (Path(result['directory'])/'snapshot.db-wal').write_bytes(b'unhashed contents')
    with pytest.raises(ValueError, match='sidecar'):
        verify_archive(result['directory'])


def test_unknown_dataset_schema_is_rejected(tmp_path):
    store = LearningStore(str(tmp_path/'data.db'))
    add_signal(store)
    with store._connect() as conn:
        conn.execute("UPDATE signal_samples SET feature_schema_version='future-v9'")
    frame = store.load_training_frame(['trend_score'])
    assert frame.empty
    assert frame.attrs['data_quality']['rejected']['unknown_schema'] == 1


def test_retention_holds_writer_reservation_across_backup(fx):
    seed_retention(fx)
    def checked_archive(*args, **kwargs):
        conn = sqlite3.connect(fx.store.database_path, timeout=.01)
        try:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                conn.execute("INSERT INTO learning_metadata VALUES ('concurrent','bad',0)")
        finally:
            conn.close()
        return create_archive(*args, **kwargs)
    with patch('learning.sources.archive.create_archive', side_effect=checked_archive):
        with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
            assert fx.store.vacuum_old_data(30)['bars'] == 1


def test_manual_archive_cli_does_not_migrate_source(tmp_path, capsys):
    import learning_cli
    source = tmp_path/'source.db'
    with sqlite3.connect(source) as conn:
        conn.execute('CREATE TABLE evidence(value INTEGER)')
    with patch('sys.argv', ['learning_cli.py', 'archive-data', '--db', str(source),
                           '--directory', str(tmp_path/'archives')]):
        learning_cli.main()
    with sqlite3.connect(source) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('evidence',)]


@pytest.mark.parametrize('missing', [None, np.nan, pd.NA])
def test_missing_scope_never_becomes_a_venue_name(missing):
    row = dict(exchange=missing, timeframe=missing, symbol='BTC/USDT', side='LONG', event_time_ms=1)
    key = setup_identity(row)
    assert key[0] == key[2] == ''


@pytest.mark.parametrize('first_scope', ['', '1h'])
def test_mixed_legacy_candidate_duplicates_are_order_independent(first_scope):
    from test_active_learning import ActiveTrainingTests, START
    from learning.training.active_learning import SELECTOR_VERSION
    fixture = ActiveTrainingTests()
    fixture.setUp()
    try:
        # Distinct immutable predictions in one captured batch. The
        # explicit strategy id sorts before the default id in DESC order.
        selection = {'batch_id': 'mixed-batch', 'selector_version': SELECTOR_VERSION}
        fixture.insert(n=1, strategy=fixture.learning.strategy_version, symbol='PROXY/USDT', audit=False,
            snapshot_changes={'active_learning': selection, 'plan': {'timeframe': first_scope}})
        fixture.insert(n=1, first=0, symbol='PROXY/USDT', audit=False,
            snapshot_changes={'active_learning': selection, 'plan': {'timeframe': '1h' if not first_scope else ''}})
        with fixture.store._connect() as conn:
            ids = [r[0] for r in conn.execute('SELECT prediction_id FROM feedback_predictions')]
            conn.execute('INSERT INTO feedback_selection_batches VALUES (?,?,?,?,?,?,?)',
                ('mixed-batch', fixture.learning.strategy_version, fixture.policy.policy_version,
                 'binance', START, START+1000, json.dumps({'captured_prediction_ids': ids,
                 'selector_version': SELECTOR_VERSION})))
        result, audit = fixture.augment()
        assert audit['added_samples'] == 1
        assert audit['excluded']['duplicate_setup'] == 1
    finally:
        fixture.doCleanups()

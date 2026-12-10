"""Opt-in, bounded scanner/paper observation bridge. Never sends exchange orders."""
from __future__ import annotations
import argparse
import asyncio
from collections import deque
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import time

from futures_demo import binance_preview as bp
from futures_demo.execution_study import DEFAULT_POLICY, POLICY_ID, SCAN_INPUT_GAP, executable
from futures_demo.demo_market_data import DemoPublicCollector, VERSION as MARKET_ADAPTER, PUBLIC_STATS_ORIGIN

STRATEGY = 'volume-first-retest-v2'
INTERVAL = 900_000
CONTRACT = dict(strategy=STRATEGY,policy='confirmed-partial-v1',values=DEFAULT_POLICY,
                reference_equity=100,risk_cap=1,risk_pct=1,max_active=1,fee_bps=6,slippage_bps=2)
CONTRACT_HASH = sha256(json.dumps(CONTRACT,sort_keys=True).encode()).hexdigest()


CANDIDATE_RECEIPT_LIMIT = 120
# Accept only public scorer enum values and reason codes. Never serialize a
# score, plan, model feature vector, or arbitrary error/free-form string.
OTHER_VERDICTS = frozenset({'NEUTRAL', 'WEAK_BULLISH', 'WEAK_BEARISH'})
SETUP_REASON_CODES = frozenset({
    'verdict', 'setup_score', 'volume_direction', 'timeframe_alignment',
    'relative_volume', 'taker_flow', 'funding_adjusted_rr', 'market_quality', 'top_setups_cap',
})
PLAN_UNOBSERVED = object()


def candidate_observations(scores):
    from scoring.models import SETUP_QUALIFYING_VERDICTS
    scores = scores if isinstance(scores, dict) else {}
    seen = []
    for symbol, canonical in sorted(bp.SYMBOLS.items()):
        score = scores.get(canonical)
        if getattr(score, 'symbol', None) != canonical:
            score = None
        verdict = getattr(score, 'verdict', None)
        if not isinstance(verdict, str) or verdict not in SETUP_QUALIFYING_VERDICTS | OTHER_VERDICTS:
            verdict = None
        plan = getattr(score, 'trade_plan', PLAN_UNOBSERVED)
        codes = getattr(score, 'setup_rejection_reasons', None)
        if not isinstance(codes, (list, tuple)):
            codes = ()
        reasons = sorted({code for code in codes if isinstance(code, str) and code in SETUP_REASON_CODES})
        seen.append(dict(symbol=symbol, verdict=verdict,
            verdict_qualifies=verdict in SETUP_QUALIFYING_VERDICTS if verdict is not None else None,
            trade_plan='unknown' if plan is PLAN_UNOBSERVED else 'missing' if plan is None else 'present',
            reported_reason_codes=reasons))
    return seen


def isolate_environment():
    os.environ.update(SCANNER_SKIP_DOTENV='1', EXCHANGE_ID='binance',
        EXCHANGE_API_KEY='', EXCHANGE_API_SECRET='', EXCHANGE_TESTNET='false',
        LEARNING_ENABLED='false', AI_BRAIN_ENABLED='false', NTFY_ENABLED='false',
        LIVE_PRICES_ENABLED='false', SCALP_RESEARCH_TAKER_FLOW='false',
        MARKET_ROUTER_ENABLED='false', TRADING_MODE='SWING_ONLY')


def build_runtime(directory, *, public_stats=False, refill_inputs=False, verify_premium_timeout=False, metadata_first=False):
    """Lazy imports: running without --record never constructs these objects."""
    isolate_environment()
    from config import EXCHANGE, LEARNING, PAPER_TRACKER, PAPER_PORTFOLIO, TRADE_LIFECYCLE
    from scanner_core import ScannerCore
    from learning.store import LearningStore
    from learning.paper_trade_tracker import PaperTradeTracker
    if EXCHANGE.api_key or EXCHANGE.api_secret or EXCHANGE.testnet or EXCHANGE.exchange_id not in {'binance','binanceusdm'}:
        raise bp.Reject('Configuration was loaded before isolation; use a fresh CLI process')
    learning = replace(LEARNING, enabled=False, strategy_version=STRATEGY,
                       database_path=str(Path(directory)/'paper.db'),
                       fee_bps_per_side=6., slippage_bps_per_side=2.)
    tracker_config = replace(PAPER_TRACKER, enabled=True, timeframe='15m', max_active_per_symbol=1,
                             intrabar_alert_enabled=False, fill_execution_audit_enabled=False,
                             repair_enabled=False)
    policy = replace(TRADE_LIFECYCLE, policy_version='confirmed-partial-v1', **DEFAULT_POLICY)
    # This tracker supplies lifecycle observations only. The separate study ledger
    # owns the 100 USDT / 1% / one-active-slot accounting, avoiding two allocations.
    portfolio = replace(PAPER_PORTFOLIO, enabled=False, account_id='demo-observation-only',
                        initial_balance_usdt=100., risk_per_trade_pct=1.,
                        max_total_open_risk_pct=1., max_same_side_open_risk_pct=1.,
                        hard_max_leverage=1., fallback_max_leverage=1., leverage_overrides={})
    tracker = PaperTradeTracker(LearningStore(learning.database_path), tracker_config,
                               policy, learning, portfolio)
    # EXCHANGE.testnet above is only a configuration-isolation guard. This
    # injected collector has its own exact Demo origin and no CCXT routes.
    scanner = ScannerCore(learning_config=learning, public_only=True, market_collector=DemoPublicCollector(public_stats=public_stats, refill_inputs=refill_inputs, verify_premium_timeout=verify_premium_timeout, metadata_first=metadata_first))
    scanner.collector.exchange.options['fetchMarkets'] = {'types':['linear']}
    scanner.collector.exchange.timeout = 30000
    return scanner, tracker


class Recorder:
    def __init__(self, directory, *, clock=None, resume=False, public_stats=False):
        self.statistics_origin=PUBLIC_STATS_ORIGIN if public_stats else bp.HOST
        self.directory = Path(directory)
        if not resume:
            self.directory.mkdir(parents=True, exist_ok=False)
        self.clock = clock or (lambda: time.time_ns()//1_000_000)
        self.last_ms = 0
        self.seen, self.last_bar, self.last_state, self.seen_paper_events = set(), {}, {}, set()
        self.setup_context, self.seen_funding = {}, set()
        self.counts = dict(cycles=0, setups=0, candles=0, demo_quotes=0, paper_states=0)
        self.issues = []
        self.candidate_diagnostics = deque(maxlen=CANDIDATE_RECEIPT_LIMIT)
        self.diagnostics_total = 0
        if resume:
            self._restore()
            self.stream = (self.directory/'arrival.jsonl').open('a',encoding='utf-8')
            return
        self.stream = (self.directory/'arrival.jsonl').open('x',encoding='utf-8')
        self.append(dict(type='dataset',contract_hash=CONTRACT_HASH, dataset_id=self.directory.name, partition='unassigned',
            policy_id=POLICY_ID, unused_for_threshold_selection=False, funding_complete=False,
            strategy_version=STRATEGY, lifecycle_policy='confirmed-partial-v1',
            provenance='scanner_public_market_and_isolated_paper_tracker',
            market_data_origin=bp.HOST,market_data_adapter=MARKET_ADAPTER,statistics_origin=self.statistics_origin,
            external_context='neutral; external news/market-cap providers not called',
            paper_portfolio_allocation_enabled=False, idle_quotes_are_health_observations=True,
            submitted_to_matching_engine=False), timestamp=False)

    def _restore(self):
        path=self.directory/'arrival.jsonl'
        if path.is_symlink() or (self.directory/'paper.db').is_symlink():
            raise bp.Reject('Resume cannot follow a recording/database symlink')
        raw=path.read_bytes()
        if len(raw)>64*1024*1024:
            raise bp.Reject('Recording exceeds bounded resume size')
        receipt=json.loads((self.directory/'receipt.json').read_text())
        if sha256(raw).hexdigest()!=receipt['input_sha256']:
            raise bp.Reject('Recording hash mismatch; reconcile before resume')
        events=[json.loads(line) for line in raw.splitlines() if line.strip()]
        if (not events or events[0].get('contract_hash')!=CONTRACT_HASH
                or events[0].get('type')!='dataset' or events[0].get('market_data_origin')!=bp.HOST
                or events[0].get('market_data_adapter')!=MARKET_ADAPTER or events[0].get('statistics_origin')!=self.statistics_origin or not (self.directory/'paper.db').is_file()):
            raise bp.Reject('Only this isolated recorder contract/database may resume')
        for event in events[1:]:
            stamp=event['received_ms']
            if stamp<self.last_ms:
                raise bp.Reject('Recording arrival order is invalid')
            self.last_ms=stamp
            kind=event['type']
            if kind=='scanner_cycle':self.counts['cycles']+=1
            elif kind in {'setup','unmeasured_setup'}:
                self.seen.add(event['id']);self.counts['setups']+=1
                if kind=='setup':
                    self.last_bar[event['id']]=event['created_ms']-INTERVAL
                    self.setup_context[event['id']]=dict(symbol=event.get('scanner_symbol',bp.SYMBOLS[event['symbol']]),created_ms=event['created_ms'])
            elif kind=='candle':
                self.last_bar[event['setup_id']]=event['bar']['event_time_ms'];self.counts['candles']+=1
            elif kind=='paper_state':
                self.last_state[event['setup_id']]=json.dumps(event['state'],sort_keys=True,default=str)
                self.counts['paper_states']+=1
            elif kind=='paper_event':self.seen_paper_events.add(event['event']['event_id'])
            elif kind=='paper_funding_settlement':
                row=event['settlement'];self.seen_funding.add((row['exchange'],row['symbol'],row['funding_time_ms']))
            elif kind=='quote':self.counts['demo_quotes']+=1
        self.issues=list(receipt.get('issues',[]))

    def append(self, event, *, timestamp=True):
        if timestamp:
            event = dict(event)
            event.setdefault('received_ms', self.clock())
            if event['received_ms'] < self.last_ms:
                raise bp.Reject('Local arrival clock moved backwards')
            self.last_ms = event['received_ms']
        self.stream.write(json.dumps(event, allow_nan=False, default=str) + '\n')
        self.stream.flush()

    def close(self):
        if not self.stream.closed:
            self.stream.flush()
            os.fsync(self.stream.fileno())
            self.stream.close()

    def receipt(self):
        raw = (self.directory/'arrival.jsonl').read_bytes()
        return dict(status='recorded' if not self.issues else 'incomplete_recording',
                    **self.counts, issues=self.issues, input_sha256=sha256(raw).hexdigest(),
                    candidate_diagnostics=dict(limit=CANDIDATE_RECEIPT_LIMIT,
                        omitted=self.diagnostics_total-len(self.candidate_diagnostics),
                        cycles=list(self.candidate_diagnostics)),
                    submitted_to_matching_engine=False, exchange_fills_verified=False,
                    independent_performance_validation=False)

    def capture_cycle(self, cycle, scanner, tracker, rules, *, quote_reader=bp.observe_quote, capture_quotes=True):
        from learning._tracker_helpers import ACTIVE_STATUSES
        issues_before = len(self.issues)
        universe, ta = scanner.last_universe, scanner.last_ta_by_symbol
        tracker.store.record_universe('binance', universe, tail=tracker.config.horizon_bars+8)
        provenance=getattr(getattr(scanner,'collector',None),'cohort_provenance',None)
        market_inputs=provenance() if provenance else None
        registration = tracker.register_setups(exchange='binance', setups=cycle.trade_setups,
            ta_by_symbol=ta, strategy_version=STRATEGY, timeframe='15m', universe=universe)
        tracker.sync_active_bars(exchange='binance', universe=universe)
        update = tracker.update_active(now_ms=self.clock())
        self.counts['cycles'] += 1
        self.append(dict(type='scanner_cycle', as_of_ms=cycle.as_of_ms,
                         symbols_scanned=cycle.symbols_scanned, symbols_failed=cycle.symbols_failed,
                         clock_skew_ms=getattr(cycle,'clock_skew_ms',None),
                         clock_skew_source='Demo_clock_estimate_not_quote_timestamp_correction',market_data_inputs=market_inputs,
                         market_data_origin=bp.HOST,market_data_adapter=MARKET_ADAPTER,statistics_origin=self.statistics_origin,
                         registration=registration, paper_update=update,
                         provenance='paper_simulation_not_exchange_execution'))
        cycle_recorded_ms = self.last_ms
        # Every scanner-selected setup enters the denominator, including those
        # rejected by the tracker because an earlier setup is still active.
        for score in cycle.trade_setups:
            symbol = next((s for s, canonical in bp.SYMBOLS.items()
                           if score.symbol in {canonical, canonical.split(':')[0]}), None)
            plan, analysis = score.trade_plan, ta.get(score.symbol)
            if symbol is None or plan is None or analysis is None:
                self.issues.append('unsupported_or_incomplete_scanner_setup')
                continue
            created = int(analysis.as_of_ms)
            ident = tracker._trade_id('binance', score.symbol.upper(), '15m', created,
                                      STRATEGY, 'confirmed-partial-v1', plan.side)
            if ident in self.seen:
                continue
            received = self.clock()
            # Freeze only feature values available at this actual decision.
            from learning.feature_schema import MODEL_FEATURE_ORDER, finite_feature, schema_metadata
            supplied = getattr(score, 'ml_features', {}) or {}
            snapshot = dict(features={k: finite_feature(supplied.get(k)) for k in MODEL_FEATURE_ORDER},
                            feature_contract=schema_metadata(), features_available_ms=received,
                            features_as_of_ms=created, sample_source='forward_demo_scanner',
                            research_only=False)
            expires = created + tracker.policy.entry_expiry_bars*INTERVAL + 2000
            original = dict(side=plan.side, entry_low=plan.entry_low, entry_high=plan.entry_high,
                            entry_price=plan.entry, stop_loss=plan.stop_loss,
                            take_profit_1=plan.take_profit_1)
            self.counts['setups'] += 1
            if expires <= received or symbol not in rules:
                # Keep missing/late records, but never manufacture a historical quote.
                self.append(dict(type='unmeasured_setup', id=ident, symbol=symbol,
                    created_ms=created, plan=original, setup_grade=score.setup_grade,
                    reason='already_expired' if expires <= received else 'demo_rules_missing', **snapshot))
                self.issues.append('unmeasured_setup:'+ident)
                self.seen.add(ident)
                continue
            self.append(dict(type='setup', id=ident, symbol=symbol, scanner_symbol=score.symbol, created_ms=created,
                received_ms=received, expires_ms=expires, interval_ms=INTERVAL, bars=[],
                plan=original, original_plan=asdict(plan), setup_grade=score.setup_grade,
                funding_reserve_pct=str(plan.funding_cost_pct), rules=rules[symbol],
                scanner_as_of_ms=cycle.as_of_ms,
                provenance='scanner_selected_retest_plan_not_an_exchange_order',market_data_inputs=market_inputs,
                market_data_origin=bp.HOST,market_data_adapter=MARKET_ADAPTER,statistics_origin=self.statistics_origin, **snapshot))
            self.seen.add(ident)
            self.last_bar[ident] = created-INTERVAL
            self.setup_context[ident] = dict(symbol=score.symbol,created_ms=created)
        with tracker.store._connect() as conn:
            trades = [dict(row) for row in conn.execute('SELECT * FROM paper_trades ORDER BY signal_time_ms,paper_trade_id')]
            events = [dict(row) for row in conn.execute('SELECT * FROM paper_trade_events ORDER BY event_id')]
            settlements = [dict(row) for row in conn.execute(
                'SELECT * FROM funding_rates WHERE funding_time_ms<=? ORDER BY funding_time_ms,symbol',
                (min(cycle.as_of_ms or self.clock(),self.clock()),))]
        # Capture bars independently of native allocation. A filter arm may
        # accept a setup which the baseline tracker blocked, so its later input
        # must still be present on the same tape.
        for ident, context in self.setup_context.items():
            bundle = universe.get(context['symbol'])
            frame = getattr(bundle,'ohlcv',{}).get('15m') if bundle is not None else None
            if frame is None:
                continue
            cutoff = min(cycle.as_of_ms or self.clock(),self.clock())
            for stamp,row in frame.iterrows():
                start = int(stamp.timestamp()*1000)
                if (start <= self.last_bar[ident] or start < context['created_ms']
                        or start >= context['created_ms']+48*INTERVAL or start+INTERVAL>cutoff):
                    continue
                if start != self.last_bar[ident]+INTERVAL:
                    self.issues.append('candle_gap:'+ident)
                    self.append(dict(type='capture_gap',setup_id=ident,
                                     expected_ms=self.last_bar[ident]+INTERVAL,actual_ms=start))
                    break
                bar = dict(event_time_ms=start,**{key:float(row[key]) for key in ('open','high','low','close','volume')})
                self.append(dict(type='candle',setup_id=ident,bar=bar))
                self.last_bar[ident]=start
                self.counts['candles']+=1
        for trade in trades:
            ident = trade['paper_trade_id']
            # Persist full native paper state, including partial/BE/TP2 fields.
            # It is not converted to exits for an entry filled at a different price.
            state = {k:v for k,v in trade.items() if k not in {'updated_at_ms','created_at_ms'}}
            fingerprint = json.dumps(state, sort_keys=True, default=str)
            if self.last_state.get(ident) != fingerprint:
                self.append(dict(type='paper_state', setup_id=ident, state=state,
                    provenance='candle_paper_lifecycle_not_demo_exchange_fill'))
                self.last_state[ident] = fingerprint
                self.counts['paper_states'] += 1
        for event in events:
            if event['event_id'] not in self.seen_paper_events:
                self.append(dict(type='paper_event', event=event,
                    provenance='candle_paper_lifecycle_not_demo_exchange_fill'))
                self.seen_paper_events.add(event['event_id'])
        for settlement in settlements:
            key=(settlement['exchange'],settlement['symbol'],settlement['funding_time_ms'])
            if key not in self.seen_funding:
                self.append(dict(type='paper_funding_settlement',settlement=settlement,
                    provenance='production_paper_funding_not_Demo_account_funding'))
                self.seen_funding.add(key)
        if not capture_quotes:
            cutoff = cycle.as_of_ms
            input_cutoff = (market_inputs or {}).get('input_cutoff_ms')
            if (set(rules) == set(bp.SYMBOLS) and cycle.symbols_scanned == len(bp.SYMBOLS)
                    and not cycle.symbols_failed and getattr(cycle, 'setup_pipeline_complete', False) is True
                    and len(self.issues) == issues_before and (market_inputs or {}).get('ready') is True
                    and type(input_cutoff) is int and type(cutoff) is int
                    and 0 < input_cutoff <= cutoff <= cycle_recorded_ms):
                self.candidate_diagnostics.append(dict(cycle=self.counts['cycles'],
                    received_ms=cycle_recorded_ms, as_of_ms=cutoff, input_cutoff_ms=input_cutoff,
                    candidates=candidate_observations(getattr(cycle, 'scores', {}))))
                self.diagnostics_total += 1
            return
        symbols = sorted({trade['symbol'].split('/')[0]+'USDT' for trade in trades
                          if trade['status'] in ACTIVE_STATUSES})
        # Include selected setups that the native per-symbol gate did not register.
        symbols = sorted(set(symbols) | {s for s in rules if any(
            score.symbol in {bp.SYMBOLS[s], bp.SYMBOLS[s].split(':')[0]} for score in cycle.trade_setups)})
        symbols = sorted(set(symbols) | set(rules))
        for symbol in symbols:
            try:
                self.append(quote_reader(symbol))
                self.counts['demo_quotes'] += 1
            except bp.Reject as error:
                self.issues.append('demo_quote:'+symbol+':'+str(error))


def check_quote_pair(recorder, symbols, quote_reader, *, scoring_cutoff_ms):
    quotes, checks = [], []
    previous_ms = recorder.last_ms
    if type(scoring_cutoff_ms) is not int or not 0 < scoring_cutoff_ms < 2**53:
        scoring_cutoff_ms = None
    for symbol in symbols:
        check = dict(source=bp.HOST, path='/fapi/v1/ticker/bookTicker', symbol=symbol,
                     scoring_cutoff_ms=scoring_cutoff_ms, **bp.quote_times(None, None, None))
        reason_code = 'invalid_quote'
        try:
            quote = quote_reader(symbol)
            if not isinstance(quote, dict):
                reason_code = 'missing_quote'
                raise bp.Reject('Missing Demo quote')
            check.update(bp.quote_times(quote.get('event_ms'), quote.get('sent_ms'), quote.get('received_ms')))
            if quote['type'] != 'quote' or quote['symbol'] != symbol:
                raise bp.Reject('Mismatched Demo quote identity')
            executable(quote, dict(received_ms=0), None)
            if quote['received_ms'] < previous_ms:
                check['previous_received_ms'] = previous_ms
                reason_code = 'arrival_clock_reversed'
                raise bp.Reject('Quote arrival clock moved backwards')
        except bp.PublicReadError as error:
            check.update(error.diagnostics)
            check.setdefault('reason_code', error.diagnostics['category'])
            recorder.issues.append(f'demo_quote:{symbol}:{error}')
        except (ValueError, KeyError, TypeError) as error:
            check.update(category='validation', stage='preflight', reason_code=reason_code, exception_class=type(error).__name__)
            recorder.issues.append(f'demo_quote:{symbol}:Demo quote validation failed')
        except Exception as error:
            check.update(category='unknown', stage='preflight', reason_code='unknown', exception_class=type(error).__name__)
            recorder.issues.append(f'demo_quote:{symbol}:Unclassified quote failure')
        else:
            previous_ms = quote['received_ms']
            quotes.append(quote)
            check.update(category='accepted', reason_code='accepted')
        checks.append(check)
    return quotes, checks


async def run_recording(args, *, runtime_factory=build_runtime, quote_reader=bp.observe_quote, info_reader=None):
    recorder = Recorder(args.output,resume=getattr(args,'resume',False),public_stats=getattr(args,'public_stats',False))
    scanner = None
    stage = 'initialization'
    quote_checks = []
    try:
        options = {k: True for k in ('public_stats', 'refill_inputs') if getattr(args, k, False)}
        scanner, tracker = runtime_factory(recorder.directory, **options)
        stage = 'demo_rules'
        rules = {}
        try:
            info = (info_reader or (lambda: bp._get('/fapi/v1/exchangeInfo')))()
            rules = {s: bp.rules_for(info, s) for s in args.symbols}
        except bp.Reject as error:
            recorder.issues.append('demo_rules:'+str(error))
        for index in range(args.cycles):
            stage = 'scanner_cycle'
            cycle = await asyncio.wait_for(scanner.run_cycle(
                symbols=[bp.SYMBOLS[s] for s in args.symbols], record_learning=False),
                timeout=args.timeout_seconds)
            if cycle.symbols_scanned != len(args.symbols) or cycle.symbols_failed or len(rules) != len(args.symbols):
                recorder.issues.append('scanner_cycle:Incomplete requested market cohort')
                break
            stage = 'quote_preflight'
            started = recorder.clock()
            quotes, checks = check_quote_pair(recorder, args.symbols, quote_reader, scoring_cutoff_ms=cycle.as_of_ms)
            quote_checks.extend(checks)
            if len(quotes) != len(args.symbols):
                ended = recorder.clock()
                recorder.append(dict(type='capture_gap', symbol='ALL', start_ms=started,
                    end_ms=ended, received_ms=ended, reason=SCAN_INPUT_GAP))
                break
            # Probes arrived before committing the scanner decision. Preserve
            # that ordering so they cannot serve as post-setup entry quotes.
            for quote in quotes:
                recorder.append(quote)
                recorder.counts['demo_quotes'] += 1
            stage = 'capture_cycle'
            recorder.capture_cycle(cycle, scanner, tracker, rules, capture_quotes=False)
            if index+1 < args.cycles:
                await asyncio.sleep(args.interval_seconds)
    except Exception as error:
        recorder.issues.append(stage+':'+(str(error) if isinstance(error,bp.Reject) else type(error).__name__))
    finally:
        if scanner is not None:
            try:
                await asyncio.wait_for(scanner.close(),timeout=15)
            except Exception as error:
                recorder.issues.append('cleanup:'+type(error).__name__)
        recorder.close()
    receipt = recorder.receipt()
    receipt['quote_checks'] = quote_checks
    audit=getattr(getattr(scanner,'collector',None),'audit',None)
    if audit is not None:receipt['market_data']=audit()
    (recorder.directory/'receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-stats',action='store_true',help='Explicitly opt in to only the three approved unsigned BTC/ETH public statistics routes')
    parser.add_argument('--refill-inputs', action='store_true', help='Once per cycle, refill at most nine timed-out preprocessing GETs')
    parser.add_argument('--resume',action='store_true',help='Continue this recorder DB/tape only after hash/contract verification')
    parser.add_argument('--record', action='store_true', help='Explicit opt-in; disabled by default')
    parser.add_argument('--output', help='New isolated directory; never existing DB')
    parser.add_argument('--symbols', nargs='+', choices=sorted(bp.SYMBOLS), default=sorted(bp.SYMBOLS))
    parser.add_argument('--cycles', type=int, default=1)
    parser.add_argument('--timeout-seconds', type=int, default=90)
    parser.add_argument('--interval-seconds', type=int, default=1)
    args = parser.parse_args(argv)
    if not args.record:
        print(json.dumps(dict(status='disabled', submitted_to_matching_engine=False)))
        return 0
    if not args.output or not 1 <= args.cycles <= 3 or not 1 <= args.interval_seconds <= 60 or not 5 <= args.timeout_seconds <= 180:
        parser.error('--record requires a new --output, 1..3 cycles and interval 1..60 seconds and timeout 5..180 seconds')
    if args.refill_inputs and args.resume:
        parser.error('Refill requires a fresh segment')
    try:
        result = asyncio.run(run_recording(args))
        print(json.dumps(result, indent=2))
        return 0 if result['status'] == 'recorded' else 2
    except (OSError, ValueError) as error:
        parser.exit(2, f'Recorder rejected: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())

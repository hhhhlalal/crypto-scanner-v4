"""P1.3a · stress-loss-gate-v1. Synthetic replays on temp dirs only."""
from dataclasses import replace

import pytest

from config import PAPER_PORTFOLIO
from learning.portfolio import stress_loss
from tests.test_p9_portfolio_replay import contract, quote, replay, setup


def locked(events, **portfolio):
    terms = contract(events)
    terms['configs']['portfolio'].update({'circuit_breakers_enabled': True, **portfolio})
    return terms


def feed(btc_mark=99.4):
    first, second = setup('BTC/USDT', 0), setup('ETH/USDT', 3)
    first['opportunity_id'], second['opportunity_id'] = 'btc', 'eth'
    return [first, quote(100, 1), quote(btc_mark, 2), second,
            quote(100, 4, 'ETH/USDT'), quote(102, 5), quote(102, 6, 'ETH/USDT')]


def outcome(report, key, branch='baseline'):
    rows = report['branches'][branch]['opportunity_accounting']['opportunities']
    return next((row['state'], row['reason']) for row in rows if row['opportunity_id'] == key)


def test_open_loss_past_the_daily_limit_blocks_a_new_entry_that_realized_loss_alone_would_allow(tmp_path):
    events = feed()
    report = replay(tmp_path, events, locked=locked(events, max_daily_realized_loss_pct=0.5,
                                                    max_equity_drawdown_pct=50))
    assert outcome(report, 'eth') == ('filled_not_funded', 'BLOCKED_STRESS_LOSS')
    # The open position still exits normally: the gate never touches exits.
    assert outcome(report, 'btc')[0] == 'funded_closed'
    assert report['branches']['baseline']['money_reconciliation']['ok']
    off = replay(tmp_path, events, name='off', locked=locked(
        events, max_daily_realized_loss_pct=0.5, max_equity_drawdown_pct=50, stress_loss_gate_enabled=False))
    assert outcome(off, 'eth')[0] == 'funded_closed'


def test_all_stops_gapped_plus_the_new_trade_past_the_drawdown_limit_blocks_it(tmp_path):
    events = feed(btc_mark=100)
    report = replay(tmp_path, events, locked=locked(events, max_daily_realized_loss_pct=50,
                                                    max_equity_drawdown_pct=2.0))
    # Alone, the first trade's gapped-stop loss is 1.5% of 100 USDT: allowed.
    assert outcome(report, 'btc')[0] == 'funded_closed'
    # With it open, both gapped stops come to about 3%: refused.
    assert outcome(report, 'eth') == ('filled_not_funded', 'BLOCKED_STRESS_LOSS')
    wider = replay(tmp_path, events, name='wider', locked=locked(
        events, max_daily_realized_loss_pct=50, max_equity_drawdown_pct=2.0, stress_stop_gap_bps=0))
    assert outcome(wider, 'eth')[0] == 'funded_closed'


def test_gate_is_off_with_the_circuit_breakers(tmp_path):
    events = feed()
    report = replay(tmp_path, events, locked=locked(
        events, circuit_breakers_enabled=False, max_daily_realized_loss_pct=0.5))
    assert outcome(report, 'eth')[0] == 'funded_closed'


def test_new_trade_stress_loss_scales_with_the_gap():
    trade = {'actual_entry_price': 100, 'stop_loss': 99}
    assert stress_loss.new_trade_stress_loss(trade, 1.0, 50) == pytest.approx(1.5)
    assert stress_loss.new_trade_stress_loss(trade, 1.0, 0) == pytest.approx(1.0)
    assert stress_loss.new_trade_stress_loss({'actual_entry_price': 100, 'stop_loss': 100}, 2.0, 50) == 2.0


def config(**changes):
    base = replace(PAPER_PORTFOLIO, **{key: value for key, value in stress_loss.PLAN_DEFAULTS.items()},
                   stress_stop_gap_bps=50.0, leverage_overrides={})
    return replace(base, **changes)


def test_risk_config_check_reports_deviations_and_impossible_settings():
    clean = stress_loss.risk_config_check(config())
    assert clean['deviations'] == [] and clean['invalid'] == []
    moved = stress_loss.risk_config_check(config(max_total_open_risk_pct=6.0, circuit_breakers_enabled=False))
    assert {item['key'] for item in moved['deviations']} == {'max_total_open_risk_pct', 'circuit_breakers_enabled'}
    broken = stress_loss.risk_config_check(config(
        risk_per_trade_pct=5.0, max_same_side_open_risk_pct=4.5,
        leverage_overrides={'BTC': 500.0}, hard_max_leverage=125.0))
    assert set(broken['invalid']) == {'risk_per_trade_pct_above_total_cap', 'same_side_cap_above_total_cap',
                                      'leverage_override_above_hard_max'}
    assert broken['leverage_overrides_above_hard_max'] == ['BTC']
    bad = stress_loss.risk_config_check(config(max_daily_realized_loss_pct=float('nan'), stress_stop_gap_bps=-1))
    assert {'max_daily_realized_loss_pct', 'stress_stop_gap_bps'} <= set(bad['invalid'])


def test_default_config_carries_the_gate_switched_on(monkeypatch):
    import dataclasses
    monkeypatch.delenv('PAPER_ACCOUNT_STRESS_LOSS_GATE', raising=False)
    monkeypatch.delenv('PAPER_ACCOUNT_STRESS_STOP_GAP_BPS', raising=False)
    fields = {f.name: f for f in dataclasses.fields(type(PAPER_PORTFOLIO))}
    assert fields['stress_loss_gate_enabled'].default is True
    assert fields['stress_stop_gap_bps'].default == 50.0

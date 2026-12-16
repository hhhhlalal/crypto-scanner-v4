"""Shared signal metadata and pure sizing adapter; no database mutations."""
import json
import math
from learning.data_quality import timeframe_to_milliseconds
from learning.risk_engine import RiskEngine, _finite


def resolve_max_leverage(config, trade):
    resolver = getattr(config, 'max_leverage_for', None)
    if callable(resolver):
        return resolver(str(trade['symbol']), trade.get('max_leverage_at_signal'))
    raw = trade.get('max_leverage_at_signal')
    if raw is None:
        raw = getattr(config, 'fallback_max_leverage', 20.0)
    return min(float(raw), float(getattr(config, 'hard_max_leverage', 125.0))), 'configured_cap'


def signal_context(bundle=None, score=None):
    liquidity = getattr(score, 'liquidity', None)
    leverage = getattr(score, 'max_leverage', None)
    if leverage is None:
        leverage = getattr(bundle, 'max_leverage', None)
    return {'max_leverage_at_signal': leverage,
        'exchange_rules_json': json.dumps(getattr(bundle, 'execution_rules', {}) or {}),
        'spread_bps_at_signal': getattr(liquidity, 'spread_bps', None),
        'bid_depth_notional_at_signal': getattr(liquidity, 'bid_notional', None),
        'ask_depth_notional_at_signal': getattr(liquidity, 'ask_notional', None)}


def calculate_sizing(config, costs, trade, snapshot, *, is_preview=False,
                     risk_per_trade_pct=None, max_leverage=None):
    """Use the same costs/rules/budgets for a preview and an observed fill."""
    trade, account = dict(trade), dict(snapshot)
    side = str(trade['side']).upper()
    leverage, source = resolve_max_leverage(config, trade)
    if max_leverage is not None:
        if isinstance(max_leverage, bool) or not math.isfinite(float(max_leverage)) or float(max_leverage) < 1:
            raise ValueError('Invalid leverage cap')
        leverage = min(leverage, float(max_leverage))
    if 'remaining_same_side_open_risk_usdt' not in account and 'remaining_same_side_risk_usdt' not in account:
        limit = account.get('max_same_side_open_risk_usdt')
        if limit is not None:
            account['remaining_same_side_open_risk_usdt'] = max(0, float(limit)-float(
                account.get('long_open_risk_usdt' if side == 'LONG' else 'short_open_risk_usdt', 0)))
    cb = account.get('circuit_breaker') or {}
    multiplier = cb.get('budget_multiplier', 1.0) if cb.get('allowed', True) else 0.0
    raw_rules = trade.get('exchange_rules_json') or '{}'
    try:
        rules = json.loads(raw_rules) if isinstance(raw_rules, str) else raw_rules
    except (TypeError, ValueError):
        rules = {}
    horizon = trade.get('tracking_horizon_bars', 0)
    if isinstance(horizon, bool) or float(horizon) < 0 or not float(horizon).is_integer():
        raise ValueError('Invalid sizing horizon')
    hours = int(horizon)*timeframe_to_milliseconds(trade.get('timeframe', '5m'))/3600000
    risk_limit = _finite(getattr(config, 'risk_per_trade_pct', 1.0))
    requested_risk = risk_limit if risk_per_trade_pct is None else _finite(risk_per_trade_pct)
    result = RiskEngine.calculate_trade_risk(symbol=trade['symbol'], side=side,
        entry_price=(trade.get('actual_entry_price') if trade.get('actual_entry_price') is not None else trade.get('planned_entry')),
        stop_loss=trade['stop_loss'], account_snapshot=account,
        risk_per_trade_pct=min(risk_limit, requested_risk),
        max_margin_per_trade_pct=getattr(config, 'max_margin_per_trade_pct', 1.0),
        max_leverage_allowed=leverage, fee_bps_per_side=costs.fee_bps_per_side,
        slippage_bps_per_side=costs.slippage_bps_per_side,
        funding_bps_per_8h=costs.funding_bps_per_8h, holding_hours=hours,
        spread_bps_at_signal=trade.get('spread_bps_at_signal') or 0.0,
        execution_model=trade.get('execution_model', 'bid-ask-single-entry-v1'),
        budget_multiplier=multiplier, exchange_rules=rules,
        visible_depth_notional=trade.get('ask_depth_notional_at_signal' if side == 'LONG' else 'bid_depth_notional_at_signal'),
        max_depth_participation_pct=getattr(config, 'max_depth_participation_pct', 1.0),
        is_preview=is_preview,
        maintenance_margin_rate_pct=(getattr(config, 'maintenance_margin_rate_pct', 1.0)
                                     if getattr(config, 'liquidation_guard_enabled', False) else None),
        liquidation_buffer_bps=getattr(config, 'liquidation_buffer_bps', 0.0))
    return result, source

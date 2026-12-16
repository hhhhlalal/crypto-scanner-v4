"""Bounded scanner AI review: shadow by default, optional veto, never reprice."""
import asyncio
import math
from dataclasses import asdict, is_dataclass


def candidate_board(board, portfolio, candidates, exchange, observed_ms):
    """Attach read-only candidate risk using the allocation graph on the same open IDs."""
    state = board.get("portfolio") or {}
    positions = state.get("positions_by_trade_id") or {}
    if not positions or portfolio is None or not state.get("risk_equity_usdt"):
        return board
    risks = {}
    with portfolio.store._connect() as conn:
        conn.execute("BEGIN")
        ids = {r[0] for r in conn.execute(
            "SELECT paper_trade_id FROM paper_portfolio_positions "
            "WHERE account_id=? AND allocation_status='OPEN'", (portfolio.account_id,))}
        if ids != set(positions):
            raise ValueError("Portfolio changed during AI snapshot")
        for symbol, side in candidates:
            gate = portfolio._correlation_gate(conn, dict(
                paper_trade_id="ai-review", symbol=symbol, side=side,
                exchange=exchange), observed_ms)
            if not gate["enabled"] or gate["insufficient_symbols"]:
                continue  # All open risk is the conservative upper bound.
            members = set(gate["cluster_members"])
            amount = sum(float(p["total_risk_at_stop_usdt"]) for p in positions.values()
                         if f"{p['symbol']} {p['side']}" in members)
            risks[(symbol, side)] = 100 * amount / float(state["risk_equity_usdt"])
    return {**board, "candidate_stop_risks": risks}


def portfolio_context(board):
    portfolio = board.get('portfolio') or {}
    mapping = {'open_positions_count': 'open_positions',
               'total_exposure_pct': 'total_exposure_pct',
               'current_drawdown_pct': 'current_drawdown_pct',
               'available_balance': 'free_balance_usdt', 'equity': 'equity_usdt'}
    values = {}
    for target, source in mapping.items():
        value = portfolio.get(source)
        if isinstance(value, bool) or value is None or not math.isfinite(float(value)):
            raise ValueError('Portfolio context unavailable: ' + source)
        value = float(value)
        if target == 'current_drawdown_pct':
            value = max(0.0, -value)  # board returns signed equity drawdown
        if value < 0:
            raise ValueError('Portfolio context unavailable: ' + source)
        values[target] = float(value)
    if values['equity'] <= 0 or portfolio.get('missing_marks', 0):
        raise ValueError('Portfolio equity unavailable')
    values['open_positions_count'] = int(values['open_positions_count'])
    risk = portfolio.get('open_risk_pct')
    if risk is not None:
        if isinstance(risk, bool) or not math.isfinite(float(risk)) or float(risk) < 0:
            raise ValueError('Invalid stop risk')
        values['correlated_stop_risk_pct'] = float(risk)
    return values


async def review_setup(brain, score, board, *, mode='shadow', timeout_seconds=8.0):
    """A veto may remove a setup, but neither mode can alter prices or sizing."""
    audit = {'mode': mode, 'state': 'error', 'would_veto': True}
    score.ai_review = audit
    try:
        if mode not in ('shadow', 'veto'):
            raise ValueError('AI_REVIEW_MODE must be shadow or veto')
        plan = score.trade_plan
        if plan is None:
            raise ValueError('Missing plan')
        expected = 'ENTER_LONG' if plan.side == 'LONG' else 'ENTER_SHORT'
        direction = 1 if plan.side == 'LONG' else -1
        prices = (plan.entry, plan.stop_loss, plan.take_profit_1, plan.current_price)
        if (plan.side not in ('LONG', 'SHORT') or
                any(not math.isfinite(float(v)) or v <= 0 for v in prices) or
                not plan.entry_low <= plan.entry <= plan.entry_high or
                direction * (plan.entry-plan.stop_loss) <= 0 or
                direction * (plan.take_profit_1-plan.entry) <= 0 or
                (plan.take_profit_2 is not None and (
                    not math.isfinite(float(plan.take_profit_2)) or
                    direction * (plan.take_profit_2-plan.take_profit_1) < 0))):
            raise ValueError('Invalid original plan geometry')
        port = portfolio_context(board)
        key = (score.symbol, plan.side)
        if key in board.get('candidate_stop_risks', {}):
            port['correlated_stop_risk_pct'] = board['candidate_stop_risks'][key]
            audit['risk_source'] = 'candidate_cluster'
        elif 'correlated_stop_risk_pct' in port:
            audit['risk_source'] = 'all_open_upper_bound'
        else:
            audit['risk_source'] = 'legacy_gross_cap'
        audit['correlated_stop_risk_pct'] = port.get('correlated_stop_risk_pct')
        features = dict(score.ml_features)
        ta = {**features, 'rsi': features.get('rsi_1h'), 'adx': features.get('adx_1h'),
              'atr_pct': features.get('atr_pct_1h'), 'volume_ratio': score.relative_volume,
              'atr_current': plan.atr, 'atr': plan.atr}
        from learning.regime import classify_regime
        regime = classify_regime(features).trend_regime
        liquidity = asdict(score.liquidity) if is_dataclass(score.liquidity) else {}
        setup = {**asdict(plan), 'direction': plan.side, 'entry_price': plan.entry,
                 'score': max(0.0, min(10.0, score.setup_score / 10.0)),
                 'setup_type': 'swing_retest'}
        decision = await asyncio.wait_for(brain.evaluate_symbol(
            symbol=score.symbol, current_price=plan.current_price, timeframe='1h',
            ta_indicators=ta, scalp_setup=setup, liquidity=liquidity,
            market_regime=regime, portfolio_state=port), timeout=timeout_seconds)
        veto = not decision.is_actionable or decision.action != expected
        audit.update(state='evaluated', action=decision.action, approved=decision.is_approved,
                     would_veto=veto, reasons=list(decision.veto_reasons),
                     modifications=list(decision.modifications), prices_applied=False, sizing_applied=False)
    except Exception as exc:
        audit.update(error=type(exc).__name__, reason=str(exc))
    if mode != 'shadow' and audit['would_veto']:
        score.actionable = False
        score.setup_rejection_reasons.append('ai_review_' + audit['state'])
    return audit

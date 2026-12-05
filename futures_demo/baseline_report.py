"""Diagnose an existing simulation ledger; does not rerun the bot or infer fills."""
from __future__ import annotations
import argparse
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
import io
import json
from pathlib import Path

from futures_demo.binance_preview import Reject, dec


def diagnose(raw):
    rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    ordered = sorted(rows, key=lambda r: datetime.fromisoformat(r['close_bar_end_utc']))
    recent = ordered[-10:]
    previous = None
    equity = peak = D(100)
    drawdown = D(0)
    trades = []
    for r in ordered:
        start = datetime.fromisoformat(r['fill_utc'])
        end = datetime.fromisoformat(r['close_bar_end_utc'])
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise Reject('Invalid ledger times')
        if previous is not None and start < previous:
            raise Reject('Reference ledger violates one-active-position constraint')
        previous = end
        net = dec(r['net_usdt'], positive=False)
        gross = dec(r['gross_usdt'], positive=False)
        trading = dec(r['trading_cost_usdt'], positive=False)
        funding = dec(r['funding_usdt'], positive=False)
        if abs(gross - trading - funding - net) > D('.00000001'):
            raise Reject('Ledger cost identity failed')
        equity += net
        if abs(equity - dec(r['equity_usdt'])) > D('.00000001'):
            raise Reject('Ledger equity identity failed')
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) / peak * 100)
        if r not in recent:
            continue
        trades.append(dict(symbol=r['symbol'], side=r['side'], setup_utc=r['setup_utc'],
                           entry_utc=r['fill_utc'], exit_utc=r['close_bar_end_utc'],
                           entry_price=r['entry'], entry_provenance='simulation_aggregate_not_exchange_fill',
                           original_stop=r['stop'], recorded_tp1_target=r['target'],
                           tp_final=None, partial_fill_price=None, partial_exit_price=None,
                           partial_then_be=r['status'] == 'BREAKEVEN_AFTER_PARTIAL',
                           status=r['status'], gross_usdt=gross, trading_cost_usdt=trading,
                           funding_usdt=funding, funding_basis=r['funding_basis'], net_usdt=net))
    positive = sum(t['net_usdt'] > 0 for t in trades)
    stop_losses = sum(t['net_usdt'] < 0 and t['status'].startswith('SL') for t in trades)
    tp_terminal = sum(t['status'] == 'TP1' for t in trades)
    partial_be = sum(t['partial_then_be'] for t in trades)
    net = sum((t['net_usdt'] for t in trades), D(0))
    return dict(source='existing_simulation_ledger_not_new_bot_run', input_sha256=sha256(raw).hexdigest(),
                closed=len(trades), wins=positive, losses=sum(t['net_usdt'] < 0 for t in trades),
                win_rate=D(positive)/len(trades) if trades else None,
                net_usdt=net, reference_start_equity=100, ending_equity=equity,
                max_realized_drawdown_pct=drawdown,
                latest_three_net_usdt=sum((t['net_usdt'] for t in trades[-3:]), D(0)),
                status_counts=dict(Counter(t['status'] for t in trades)),
                losing_time_exits=sum(t['net_usdt'] < 0 and t['status'].startswith('TIME_STOP') for t in trades),
                losing_sl_exits=stop_losses, recorded_tp1_terminal=tp_terminal,
                recorded_partial_then_be=partial_be,
                unfilled_setups=None, net_pnl_per_setup=None, fill_rate=None,
                planned_risk_cap_verified=False,
                missing=['all_unfilled_setups', 'opening_bid_ask_timestamps', 'execution_report',
                         'partial_exit_quantity_price_time', 'final_tp_field', 'signal_time_rules_and_sizing'],
                experimental_target=dict(nine_positive_of_ten=positive >= 9 and len(trades) == 10,
                                         at_most_one_losing_sl=stop_losses <= 1,
                                         at_least_five_tp=tp_terminal >= 5,
                                         at_least_two_partial_then_be=partial_be >= 2,
                                         achieved=positive >= 9 and len(trades) == 10 and stop_losses <= 1
                                         and tp_terminal >= 5 and partial_be >= 2),
                uncertainty='Ten diagnostic simulations; independent validation missing; no acceptance decision',
                trades=trades)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(diagnose(Path(args.ledger).read_bytes()), default=str, indent=2))
    except (Reject, KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(2, f'Baseline rejected: {error}\n')


if __name__ == '__main__':
    main()

# Paper trial: 20-day momentum (paper only)

Run this once a day. It is safe to run more than once:

```bash
python3 deploy/paper/paper_momentum.py --dir /path/to/trial-folder
```

It needs only Python 3 (standard library) and network access to data.binance.vision. It sends no orders and
uses no API key. Each run prints `report.md`; that file is the daily report to pass on.

Files in this folder:

- `paper_momentum.py`: the script (copy it into the trial folder, or pass `--dir`).
- `config.json`: the rule, coins and costs. Do not edit it during a trial; start a new folder and `trial_id` instead.
- `decisions.csv`: the forward record, one row per coin per signal day, with the time it was recorded. Append-only.
- `ledger.csv`: P&L per holding period, rebuilt from `decisions.csv` and the cached data on every run.
- `summary.json`, `report.md`: latest totals and the comparison with the 2026 backtest.
- `runs.jsonl`: one line per run.
- `data/`: cached archive files (daily candles, hourly fill prices, monthly funding).

How to read it:

- A period is "waiting for prices" until data.binance.vision publishes the hourly file for the fill day
  (about 10 to 18 hours after that day ends).
- Funding for the current month is added once its monthly file appears, early the next month.
- Judge the trial after at least 90 days, not after a few weeks.

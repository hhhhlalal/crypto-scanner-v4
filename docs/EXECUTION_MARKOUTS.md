# Post-fill markouts and fill clocks (P1.1, markout-v1)

## Markouts

For every PAPER fill on the live quote path (entry, partial take-profit, exit)
the execution service records the mid price of the first quote at or after
1, 5, 30 and 60 seconds, in table `paper_fill_markouts`:

    markout_bps = order direction × (mid − fill price) / fill price × 10 000

The order direction is +1 for a buy (a LONG entry, a SHORT exit) and −1 for a
sell. A negative value means the price moved against the order right after it
filled. The mid excludes the spread, so a buy at the ask starts near −spread/2.

- Only quotes of the same contract, with an exchange time at or after the
  mark, count. A quote from before the fill is never used.
- If the first quote after a mark arrives more than 2 s late (disconnect,
  late message), the row is `late_quote` with no number. If no quote comes in
  time, the row is `missing`. Neither enters the averages. Expiry runs on the
  stream's own clock, so a quote still waiting in the queue is never counted
  missing.
- Rows are written once and never overwritten (`INSERT OR IGNORE`). A failed
  write keeps the rows for the next batch and never stops matching.
- `learning.execution.markout.summary(conn)` gives mean, median and the share of adverse
  markouts per strategy, version, leg and horizon.
- `markouts_for(fills_from_events(conn), quotes_from_tape(session))` rebuilds
  the same rows offline from a recorded execution tape, in arrival order. A
  test checks that the offline rows equal the live ones.

## Fill clocks

Each fill event's metadata now carries `quote_received_ms` (arrival of the
quote that filled it) next to the exchange time (`event_time_ms`) and
`matched_at_ms` (the matcher's clock). The service also keeps p50/p95/p99 of
`fill_event_to_commit_ms`, the exchange-to-commit time of quotes that filled
or closed a position, beside the existing stages:

| Stage | Metric |
|---|---|
| exchange → arrival | `receive_age_ms` |
| arrival → matcher start | `queue_ms` |
| SQLite lock wait | `db_wait_ms` |
| matching | `matching_ms` |
| exchange → commit, all quotes / fills only | `event_to_commit_ms` / `fill_event_to_commit_ms` |

## Not done yet

- Book staleness at fill time is recorded per fill by fill-quality-v1 (#102,
  `ladder_age_ms`), not as a service percentile.
- Cost split by these clocks, and stress replays (partial fills, late quotes,
  disconnects, gaps, exits into thin books) beyond the cases in the tests.

Rollback: revert the commit. The table and metadata fields are additive; old
rows are unchanged.

"""In nhanh trạng thái lệnh paper trong cơ sở dữ liệu học, chỉ đọc.

Chạy: python scripts/diag_paper.py
Dùng LEARNING_DB_PATH nếu có, không thì data/learning.db.
"""
import os
import sqlite3, time
from datetime import datetime, timezone
from pathlib import Path

DB = os.getenv("LEARNING_DB_PATH", "data/learning.db")
TF_MS = {"1m": 60000, "5m": 300000, "15m": 900000, "1h": 3600000, "4h": 14400000, "1d": 86400000}

def iso(ms):
    if ms is None:
        return None
    return datetime.fromtimestamp(int(ms)/1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

now = int(time.time()*1000)
print("NOW:", iso(now))
if not Path(DB).is_file():
    raise SystemExit(f"Không thấy cơ sở dữ liệu: {DB}")
# Chỉ đọc: không tạo tệp rỗng và không ghi vào cơ sở dữ liệu đang chạy.
conn = sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
conn.row_factory = sqlite3.Row

print("\n== status counts ==")
for r in conn.execute("SELECT status, COUNT(*) n, MIN(updated_at_ms) mn, MAX(updated_at_ms) mx FROM paper_trades GROUP BY status ORDER BY n DESC"):
    print(dict(r), "age_last_update_days=", round((now-int(r["mx"]))/86400000,2))

print("\n== bars freshness ==")
for r in conn.execute("SELECT exchange, timeframe, COUNT(*) n, MIN(event_time_ms) mn, MAX(event_time_ms) mx, MAX(ingested_at_ms) ing FROM bars GROUP BY exchange, timeframe"):
    d = dict(r)
    print(d, "last_bar=", iso(d["mx"]), "last_ingest_days_ago=", round((now-int(d["ing"]))/86400000,2))

print("\n== DATA_REPAIR_PENDING trades ==")
rows = conn.execute("""
  SELECT paper_trade_id, symbol, timeframe, side, status, signal_time_ms,
         data_gap_expected_ms, data_gap_detected_at_ms, data_gap_repair_attempts,
         fill_time_ms, entry_touch_time_ms, created_at_ms, updated_at_ms,
         tracking_horizon_bars, entry_expiry_bars, actual_entry_price, planned_entry
  FROM paper_trades WHERE status='DATA_REPAIR_PENDING'
  ORDER BY signal_time_ms DESC LIMIT 40
""").fetchall()
print("count shown:", len(rows))
for r in rows:
    d = dict(r)
    iv = TF_MS.get(d["timeframe"], 900000)
    sig = int(d["signal_time_ms"])
    print("\n-", d["paper_trade_id"], d["symbol"], d["timeframe"], d["side"])
    print("    signal=", iso(sig), "gap_expected=", iso(d["data_gap_expected_ms"]),
          "detected=", iso(d["data_gap_detected_at_ms"]))
    print("    fill=", iso(d["fill_time_ms"]), "entry_touch=", iso(d["entry_touch_time_ms"]))
    print("    updated=", iso(d["updated_at_ms"]), "attempts=", d["data_gap_repair_attempts"],
          "updated_days_ago=", round((now-int(d["updated_at_ms"]))/86400000,2))
    # window bars
    end = sig + int(d["tracking_horizon_bars"])*iv
    times = [int(x["event_time_ms"]) for x in conn.execute(
        "SELECT event_time_ms FROM bars WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=? AND event_time_ms<=? ORDER BY event_time_ms",
        (d["exchange"] if "exchange" in d.keys() else "binance", d["symbol"], d["timeframe"], sig, end))]
    exp = [sig + i*iv for i in range(int(d["tracking_horizon_bars"]))]
    have = set(times)
    missing = [iso(e) for e in exp if e not in have]
    print("    window:", iso(sig), "->", iso(end), "bars_in_db_in_window=", len(times))
    print("    missing_count_in_window=", len(missing), "first_missing=", missing[:5])

conn.close()

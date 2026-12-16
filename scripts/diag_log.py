"""Lọc các dòng lỗi và paper trong phần cuối một tệp log.

Chạy: python scripts/diag_log.py logs/scanner_YYYY-MM-DD.log [số_dòng]
"""
import sys, io

KW = ["Không ghi được learning", "Traceback", "Error", "error", "Exception",
      "lỗi", "paper_tracker", "update_active", "DATA_REPAIR", "Paper",
      "learning dataset", "record_cycle", "portfolio"]

path = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
with io.open(path, "r", encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
tail = lines[-n:]
print("file:", path, "total_lines:", len(lines), "showing_last:", len(tail))
hits = [(i, l.rstrip()) for i, l in enumerate(tail) if any(k in l for k in KW)]
print("matches:", len(hits))
for i, l in hits[-60:]:
    print(l)

"""Kiểm tra nhanh môi trường trước khi chạy scanner."""
from __future__ import annotations

import importlib
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from packaging.version import Version

REQUIRED = [
    "aiohttp",
    "ccxt",
    "numpy",
    "pandas",
    "pandas_ta_classic",
    "lightgbm",
    "sklearn",
    "dotenv",
    "loguru",
]

print(f"Python: {sys.version.split()[0]}")
if sys.version_info < (3, 10):
    print("❌ Cần Python 3.10 trở lên.")
    raise SystemExit(1)

failed = []
for name in REQUIRED:
    try:
        module = importlib.import_module(name)
        version = getattr(module, "__version__", "?")
        print(f"✅ {name}: {version}")
    except Exception as exc:  # noqa: BLE001
        failed.append((name, str(exc)))
        print(f"❌ {name}: {exc}")

if failed:
    print("\nMột hoặc nhiều dependency chưa cài đúng. Hãy chạy:")
    print("  pip install -r requirements.txt")
    raise SystemExit(2)


# pandas-ta-classic requires NumPy 2.x in the dependency set used by this project.
try:
    import numpy as np
    np_ver = Version(np.__version__)
    if np_ver < Version("2.0.0"):
        print(f"❌ NumPy {np.__version__} quá cũ. Project này cần NumPy 2.x.")
        raise SystemExit(3)
except Exception as exc:
    print(f"❌ Không xác thực được phiên bản NumPy: {exc}")
    raise SystemExit(3)

print("\n✅ Môi trường đủ dependency để chạy scanner.")

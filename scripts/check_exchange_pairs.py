"""Kiểm tra nhanh việc discover Top-N USDT contracts trên sàn đã cấu hình.

Chạy: python scripts/check_exchange_pairs.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import EXCHANGE, SCANNER
from data_collector import DataCollector


async def main():
    collector = DataCollector(public_only=True)
    try:
        pairs = await collector.get_top_n_usdt_pairs(SCANNER.top_n_symbols)
        print(f"✅ Discover thành công: {len(pairs)} pairs")
        print("Top 20:")
        for i, pair in enumerate(pairs[:20], 1):
            print(f"{i:>2}. {pair}")
    except Exception as exc:
        print(f"❌ Discover thất bại: {type(exc).__name__}: {exc}")
        raise
    finally:
        await collector.close()


if __name__ == "__main__":
    print(f"Exchange: {EXCHANGE.exchange_id}")
    asyncio.run(main())

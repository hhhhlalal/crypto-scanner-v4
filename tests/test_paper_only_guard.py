"""Chặn code đặt lệnh thật hoặc gọi endpoint riêng của sàn.

Scanner chỉ chạy PAPER. Test quét mọi file .py của dự án (trừ test và bộ
công cụ agent) và hỏng nếu thấy lệnh gọi hàm đặt/hủy lệnh, đổi đòn bẩy, rút
tiền, đọc số dư/vị thế, hoặc chuỗi endpoint private của Binance. Nếu sau này
thật sự cần một ngoại lệ, phải thêm có chủ ý vào ``ALLOWED`` kèm lý do.
"""

import ast
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_PREFIXES = ("tests/", ".agents/", ".git/")

# Tên hàm ccxt (và biến thể camelCase) ghi hoặc đọc dữ liệu riêng của tài khoản.
FORBIDDEN_CALLS = {
    "create_order", "createOrder", "create_market_order", "createMarketOrder",
    "create_limit_order", "createLimitOrder", "create_orders", "createOrders",
    "create_market_buy_order", "create_market_sell_order",
    "create_limit_buy_order", "create_limit_sell_order",
    "create_stop_order", "createStopOrder", "create_reduce_only_order",
    "edit_order", "editOrder", "cancel_order", "cancelOrder",
    "cancel_all_orders", "cancelAllOrders", "cancel_orders", "cancelOrders",
    "set_leverage", "setLeverage", "set_margin_mode", "setMarginMode",
    "set_position_mode", "setPositionMode", "add_margin", "reduce_margin",
    "withdraw", "transfer", "fetch_balance", "fetchBalance",
    "fetch_positions", "fetchPositions", "fetch_my_trades", "fetchMyTrades",
    "fetch_open_orders", "fetchOpenOrders", "fetch_orders", "fetchOrders",
}
# ccxt implicit API: fapiPrivatePostOrder, privatePostOrder, sapiPost...
FORBIDDEN_ATTRIBUTE = re.compile(r"^(fapi|dapi|papi|eapi)?[pP]rivate[A-Z]|^sapi[A-Z]")
# Endpoint REST private của Binance trong chuỗi. ``/api/...`` (spot) chỉ bị
# tính khi chuỗi có chữ binance, để không nhầm route của dashboard nội bộ.
_PRIVATE_PATH = (r"v\d+/(order|batchOrders|allOpenOrders|leverage|marginType|"
                 r"positionSide|account|balance|positionRisk|userTrades|listenKey)\b")
FORBIDDEN_STRING = re.compile(r"/(fapi|dapi|papi)/" + _PRIVATE_PATH)
FORBIDDEN_SPOT_STRING = re.compile(r"binance[^\s'\"]*/api/" + _PRIVATE_PATH, re.IGNORECASE)
ALLOWED = set()  # {(relative_path, name)}


def project_python_files():
    try:
        listed = subprocess.run(
            ["git", "ls-files", "*.py"], cwd=ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        listed = [str(path.relative_to(ROOT)) for path in ROOT.rglob("*.py")]
    for relative in listed:
        normalized = relative.replace("\\", "/")
        if normalized.startswith(EXCLUDED_PREFIXES):
            continue
        yield normalized, ROOT / relative


def violations_in_source(relative, source):
    found = []
    tree = ast.parse(source, filename=relative)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (
                func.id if isinstance(func, ast.Name) else None)
            if name in FORBIDDEN_CALLS and (relative, name) not in ALLOWED:
                found.append(f"{relative}:{node.lineno} gọi {name}()")
        if isinstance(node, ast.Attribute) and FORBIDDEN_ATTRIBUTE.match(node.attr):
            if (relative, node.attr) not in ALLOWED:
                found.append(f"{relative}:{node.lineno} dùng API private {node.attr}")
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and (FORBIDDEN_STRING.search(node.value)
                     or FORBIDDEN_SPOT_STRING.search(node.value))):
            found.append(f"{relative}:{node.lineno} chứa endpoint private")
    return found


class PaperOnlyGuardTests(unittest.TestCase):
    def test_project_has_no_live_order_or_private_endpoint_calls(self):
        problems = []
        for relative, path in project_python_files():
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            problems.extend(violations_in_source(relative, source))
        self.assertEqual(problems, [], "\n".join(problems))

    def test_guard_catches_known_patterns(self):
        sample = (
            "async def go(ex):\n"
            "    await ex.create_order('BTC/USDT', 'market', 'buy', 1)\n"
            "    await ex.fapiPrivatePostOrder({})\n"
            "    url = 'https://fapi.binance.com/fapi/v1/order'\n"
            "    spot = 'https://api.binance.com/api/v3/account'\n"
            "    await ex.fetch_ticker('BTC/USDT')\n"
        )
        problems = violations_in_source("sample.py", sample)
        self.assertEqual(len(problems), 4, problems)

    def test_public_market_data_calls_are_allowed(self):
        sample = (
            "async def go(ex):\n"
            "    await ex.fetch_ohlcv('BTC/USDT', '1h')\n"
            "    await ex.fetch_order_book('BTC/USDT', 20)\n"
            "    url = 'https://fapi.binance.com/fapi/v1/depth'\n"
            "    route = '/api/v1/account/history'\n"
        )
        self.assertEqual(violations_in_source("sample.py", sample), [])


if __name__ == "__main__":
    unittest.main()

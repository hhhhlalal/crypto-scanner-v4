"""Đường dẫn cũ của ``learning.research.paper_backtest_reconcile``.

Giữ để import, ``patch()`` và ``python -m learning.paper_backtest_reconcile`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/research/paper_backtest_reconcile.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.research.paper_backtest_reconcile", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.research.paper_backtest_reconcile")

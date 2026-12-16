"""Đường dẫn cũ của ``learning.tracking.trade_lifecycle``.

Giữ để import, ``patch()`` và ``python -m learning.trade_lifecycle`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/tracking/trade_lifecycle.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.tracking.trade_lifecycle", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.tracking.trade_lifecycle")

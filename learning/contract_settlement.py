"""Đường dẫn cũ của ``learning.portfolio.contract_settlement``.

Giữ để import, ``patch()`` và ``python -m learning.contract_settlement`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/portfolio/contract_settlement.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.portfolio.contract_settlement", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.portfolio.contract_settlement")

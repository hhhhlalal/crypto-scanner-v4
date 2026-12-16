"""Đường dẫn cũ của ``learning.evaluation.tp1_odds``.

Giữ để import, ``patch()`` và ``python -m learning.tp1_odds`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/evaluation/tp1_odds.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.evaluation.tp1_odds", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.evaluation.tp1_odds")

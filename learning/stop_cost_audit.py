"""Đường dẫn cũ của ``learning.evaluation.stop_cost_audit``.

Giữ để import, ``patch()`` và ``python -m learning.stop_cost_audit`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/evaluation/stop_cost_audit.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.evaluation.stop_cost_audit", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.evaluation.stop_cost_audit")

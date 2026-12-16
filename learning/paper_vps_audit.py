"""Đường dẫn cũ của ``learning.evaluation.paper_vps_audit``.

Giữ để import, ``patch()`` và ``python -m learning.paper_vps_audit`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/evaluation/paper_vps_audit.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.evaluation.paper_vps_audit", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.evaluation.paper_vps_audit")

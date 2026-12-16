"""Đường dẫn cũ của ``learning.execution.execution_tape``.

Giữ để import, ``patch()`` và ``python -m learning.execution_tape`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/execution/execution_tape.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.execution.execution_tape", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.execution.execution_tape")

"""Đường dẫn cũ của ``learning.labs.us_sessions``.

Giữ để import, ``patch()`` và ``python -m learning.us_sessions`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/labs/us_sessions.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.labs.us_sessions", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.labs.us_sessions")

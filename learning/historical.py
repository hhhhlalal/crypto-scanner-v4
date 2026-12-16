"""Đường dẫn cũ của ``learning.sources.historical``.

Giữ để import, ``patch()`` và ``python -m learning.historical`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/sources/historical.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.sources.historical", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.sources.historical")

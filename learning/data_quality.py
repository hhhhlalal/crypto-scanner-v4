"""Đường dẫn cũ của ``learning.storage.data_quality``.

Giữ để import, ``patch()`` và ``python -m learning.data_quality`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/storage/data_quality.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.storage.data_quality", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.storage.data_quality")

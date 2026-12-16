"""Đường dẫn cũ của ``learning.capture.replay_inputs``.

Giữ để import, ``patch()`` và ``python -m learning.replay_inputs`` cũ vẫn chạy. Tên này
trỏ tới đúng mô-đun mới, nên mọi thay đổi chỉ cần làm ở learning/capture/replay_inputs.py.
"""

import importlib
import sys

if __name__ == "__main__":
    import runpy

    runpy.run_module("learning.capture.replay_inputs", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = importlib.import_module("learning.capture.replay_inputs")

"""Pipeline dữ liệu, paper tracking, backtest và adaptive learning.

Module này cố ý tách khỏi execution tiền thật. Nó chỉ ghi dữ liệu
point-in-time, theo dõi setup LONG/SHORT, tạo nhãn, đánh giá ngoài mẫu và
quản lý model ứng viên.
"""

from learning.store import LearningStore

__all__ = ["LearningStore"]

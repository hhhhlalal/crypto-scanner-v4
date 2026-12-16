"""Pytest hooks dùng chung.

capital-eligibility-v1 (P0.5) chặn cấp vốn paper cho tín hiệu thiếu rule
contract hoặc thiếu độ sâu phía khớp. Các test dưới đây có fixture dựng trước
cổng này: tín hiệu không có ``quantity_step`` hoặc không có độ sâu, và chúng
kiểm tra hành vi khác (sizing, breaker, book walk, recovery...). Chúng chạy ở
chế độ rollback ``require_rules_and_depth_for_capital=False``, nên đồng thời là
bằng chứng rằng rollback giữ nguyên hành vi cũ. Cổng mới được kiểm thử riêng ở
``tests/test_p05b_capital_eligibility.py``. Test mới không được thêm vào danh
sách này.
"""

import atexit
import os
import shutil
import tempfile
from types import SimpleNamespace

import pytest

# Pytest nạp tệp này trước mọi mô-đun dự án. Đặt cơ sở dữ liệu và log mặc định
# vào thư mục tạm để test, kể cả tiến trình con, không ghi vào data/learning.db
# hoặc logs/ thật, kể cả khi shell đã đặt LEARNING_DB_PATH.
_TEST_STORAGE = tempfile.mkdtemp(prefix="crypto-scanner-tests-")
os.environ["LEARNING_DB_PATH"] = os.path.join(_TEST_STORAGE, "learning.db")
os.environ["LOG_DIR"] = os.path.join(_TEST_STORAGE, "logs")
atexit.register(shutil.rmtree, _TEST_STORAGE, ignore_errors=True)

# Các fixture có sẵn được viết cho policy trước rr-guard-v1 (chốt 50% ở 0.8R,
# không có cổng R:R ròng) và khóa cơ chế khớp, phí, vốn của policy đó. Chúng
# chạy với policy cũ; tests/test_rr_guard.py dựng policy rr-guard tường minh và
# kiểm tra mặc định thật trong một tiến trình con với môi trường sạch.
LEGACY_POLICY_ENV = {
    "PLAN_POLICY_VERSION": "confirmed-partial-v1",
    "PLAN_PARTIAL_TP_R": "0.8",
    "PLAN_PARTIAL_TP_FRACTION": "0.5",
    "MIN_NET_RR": "0",
}
os.environ.update(LEGACY_POLICY_ENV)

LEGACY_CAPITAL_INPUT_TESTS = frozenset({
    "tests/test_book_walk_entry.py::LiveMatchingBookWalkTests::test_large_position_walks_book_and_stays_within_risk",
    "tests/test_book_walk_entry.py::LiveMatchingBookWalkTests::test_without_ladder_fill_stays_at_ask",
    "tests/test_learning_pipeline.py::PaperTradeTrackerTests::test_data_gap_is_retryable_and_does_not_void_open_position",
    "tests/test_learning_pipeline.py::PaperPortfolioTests::test_daily_loss_circuit_breaker_blocks_funding_but_keeps_tracking",
    "tests/test_learning_pipeline.py::PaperPortfolioTests::test_new_position_sizes_from_drawn_down_point_in_time_equity",
    "tests/test_learning_pipeline.py::PaperPortfolioTests::test_one_percent_sizing_live_equity_and_idempotent_settlement",
    "tests/test_learning_pipeline.py::PaperPortfolioTests::test_portfolio_keeps_observing_trade_rejected_by_exchange_rules",
    "tests/test_learning_pipeline.py::PaperPortfolioTests::test_short_uses_coin_leverage_without_double_multiplying_pnl",
    "tests/test_live_price_matching.py::LivePriceMatchingTests::test_live_price_entry_fill_and_tp_exit",
    "tests/test_live_prices.py::PriceTests::test_price_updates_move_pnl_without_resolving_gap_or_mutating_account",
    "tests/test_p1_correctness.py::test_partial_equity_and_dashboard_use_same_executed_r",
    "tests/test_p2_risk_execution.py::test_disconnect_blocks_new_entry_then_fresh_quotes_resume",
    "tests/test_p2_risk_execution.py::test_missing_marks_block_allocation_even_with_breaker_disabled",
    "tests/test_p2_risk_execution.py::test_peak_is_causal_and_historical_inspection_cannot_rewind_breaker",
    "tests/test_p2_risk_execution.py::test_blocked_entry_and_recovery_are_replay_deterministic",
    "tests/test_p2_risk_execution.py::test_orphan_position_is_not_silently_ignored_by_equity",
    "tests/test_p8_sizing_correctness.py::test_agent_preview_matches_actual_bid_ask_allocation",
    "tests/test_p8_sizing_correctness.py::test_min_notional_rejection_matches_preview_and_allocator",
    "tests/test_p8_sizing_correctness.py::test_configured_risk_cap_is_shared_by_default_preview_and_allocation",
    "tests/test_paper_recovery.py::RecoveryTests::test_since_fetch_is_claimed_once_then_resumes_same_trade_after_restart",
    "tests/test_portfolio_guard_intrabar.py::PortfolioGuardIntrabarTests::test_fourth_correlated_long_is_observation_only",
    "tests/test_portfolio_guard_intrabar.py::PortfolioGuardIntrabarTests::test_total_risk_budget_scales_then_blocks_same_side_positions",
    "tests/test_single_entry_execution.py::SingleEntryExecutionTests::test_no_chase_no_scale_in_and_one_percent_all_in",
    "tests/test_single_entry_execution.py::SingleEntryExecutionTests::test_retry_budget_is_halved_before_allocation",
    "tests/test_training_dashboard.py::TrainingDashboardServiceTests::test_snapshot_separates_waiting_and_open_with_account_pnl",
})


@pytest.fixture(autouse=True)
def _legacy_capital_inputs(request, monkeypatch):
    nodeid = request.node.nodeid.split("[", 1)[0]
    if nodeid not in LEGACY_CAPITAL_INPUT_TESTS:
        yield
        return
    import learning.portfolio.execution as execution
    import learning.portfolio.capital_eligibility as eligibility

    rollback = SimpleNamespace(require_rules_and_depth_for_capital=False)
    monkeypatch.setattr(
        execution, "capital_eligibility",
        lambda _config, trade: eligibility.capital_eligibility(rollback, trade),
    )
    yield

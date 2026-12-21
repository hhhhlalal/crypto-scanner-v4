# Bảng SQLite

Tệp này do [schema_map.py](../scripts/schema_map.py) sinh ra. Đừng sửa tay. Sau khi
thêm hoặc đổi bảng, chạy `python scripts/schema_map.py` rồi commit kết quả.

Mọi bảng nằm trong `LEARNING_DB_PATH` (mặc định `data/learning.db`), trừ những bảng
ghi rõ tệp riêng. **Lúc tạo** cho biết bảng có ngay khi mở `LearningStore`, hay chỉ
xuất hiện khi mô-đun định nghĩa nó chạy lần đầu. Khóa chính được in đậm.

| Bảng | Định nghĩa ở | Lúc tạo | Tệp | Số cột |
| --- | --- | --- | --- | --- |
| [`adaptive_cycles`](#adaptive_cycles) | [learning/training/adaptive_cycle.py](../learning/training/adaptive_cycle.py) | lần chạy đầu | learning.db | 5 |
| [`bars`](#bars) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 10 |
| [`contract_lifecycle`](#contract_lifecycle) | [learning/sources/funding_schedule.py](../learning/sources/funding_schedule.py) | lần chạy đầu | learning.db | 8 |
| [`contract_settlements`](#contract_settlements) | [learning/portfolio/contract_settlement.py](../learning/portfolio/contract_settlement.py) | lần chạy đầu | learning.db | 8 |
| [`deribit_dvol_bars`](#deribit_dvol_bars) | [market/deribit_dvol.py](../market/deribit_dvol.py) | lần chạy đầu | learning.db | 8 |
| [`derivatives_metrics`](#derivatives_metrics) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 10 |
| [`display_candles`](#display_candles) | [learning/capture/market_observatory.py](../learning/capture/market_observatory.py) | lần chạy đầu | learning.db | 12 |
| [`display_equity`](#display_equity) | [learning/capture/market_observatory.py](../learning/capture/market_observatory.py) | lần chạy đầu | learning.db | 3 |
| [`economic_drift_state`](#economic_drift_state) | [learning/economics/drift.py](../learning/economics/drift.py) | lần chạy đầu | learning.db | 4 |
| [`economic_refresh_attempts`](#economic_refresh_attempts) | [learning/economics/drift.py](../learning/economics/drift.py) | lần chạy đầu | learning.db | 8 |
| [`feedback_cursors`](#feedback_cursors) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 2 |
| [`feedback_labels`](#feedback_labels) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 7 |
| [`feedback_predictions`](#feedback_predictions) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 14 |
| [`feedback_progress`](#feedback_progress) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 5 |
| [`feedback_selection_batches`](#feedback_selection_batches) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 7 |
| [`feedback_statistics`](#feedback_statistics) | [learning/training/feedback_store.py](../learning/training/feedback_store.py) | lần chạy đầu | learning.db | 14 |
| [`funding_conflicts`](#funding_conflicts) | [learning/sources/funding_schedule.py](../learning/sources/funding_schedule.py) | lần chạy đầu | learning.db | 6 |
| [`funding_interval_observations`](#funding_interval_observations) | [learning/sources/funding_schedule.py](../learning/sources/funding_schedule.py) | lần chạy đầu | learning.db | 6 |
| [`funding_mark_supplements`](#funding_mark_supplements) | [learning/sources/funding_schedule.py](../learning/sources/funding_schedule.py) | lần chạy đầu | learning.db | 6 |
| [`funding_rates`](#funding_rates) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 6 |
| [`learning_efficacy_runs`](#learning_efficacy_runs) | [learning/learning_efficacy.py](../learning/learning_efficacy.py) | lần chạy đầu | learning.db | 6 |
| [`learning_metadata`](#learning_metadata) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 3 |
| [`liquidity_snapshots`](#liquidity_snapshots) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 15 |
| [`live_prices`](#live_prices) | [market/live_prices.py](../market/live_prices.py) | lần chạy đầu | learning.db | 6 |
| [`macro_correlation_runs`](#macro_correlation_runs) | [market/macro_correlation.py](../market/macro_correlation.py) | lần chạy đầu | learning.db | 4 |
| [`macro_correlations`](#macro_correlations) | [market/macro_correlation.py](../market/macro_correlation.py) | lần chạy đầu | learning.db | 10 |
| [`macro_daily_vintages`](#macro_daily_vintages) | [market/macro_correlation.py](../market/macro_correlation.py) | lần chạy đầu | learning.db | 6 |
| [`mark_price_bars`](#mark_price_bars) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 9 |
| [`market_router_decisions`](#market_router_decisions) | [learning/capture/market_router.py](../learning/capture/market_router.py) | lần chạy đầu | learning.db | 5 |
| [`market_router_links`](#market_router_links) | [learning/capture/market_router.py](../learning/capture/market_router.py) | lần chạy đầu | learning.db | 2 |
| [`market_router_opportunities`](#market_router_opportunities) | [learning/capture/market_router.py](../learning/capture/market_router.py) | lần chạy đầu | learning.db | 4 |
| [`market_router_state`](#market_router_state) | [learning/capture/market_router.py](../learning/capture/market_router.py) | lần chạy đầu | learning.db | 2 |
| [`model_runs`](#model_runs) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 12 |
| [`observations`](#observations) | [learning/capture/paper_observer.py](../learning/capture/paper_observer.py) | lần chạy đầu | nhật ký PAPER riêng hoặc tệp L2 | 4 |
| [`outcome_factory_cursors`](#outcome_factory_cursors) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 11 |
| [`paper_account_ledger`](#paper_account_ledger) | [learning/portfolio/account_ledger.py](../learning/portfolio/account_ledger.py) | lần chạy đầu | learning.db | 18 |
| [`paper_accounts`](#paper_accounts) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 6 |
| [`paper_circuit_breaker_audit`](#paper_circuit_breaker_audit) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 11 |
| [`paper_equity_peak_evidence`](#paper_equity_peak_evidence) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 5 |
| [`paper_equity_peaks`](#paper_equity_peaks) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 3 |
| [`paper_equity_step_marks`](#paper_equity_step_marks) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 3 |
| [`paper_fill_markouts`](#paper_fill_markouts) | [learning/execution/markout.py](../learning/execution/markout.py) | lần chạy đầu | learning.db | 13 |
| [`paper_intrabar_alerts`](#paper_intrabar_alerts) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 14 |
| [`paper_portfolio_events`](#paper_portfolio_events) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 9 |
| [`paper_portfolio_positions`](#paper_portfolio_positions) | [learning/portfolio/schema.py](../learning/portfolio/schema.py) | lần chạy đầu | learning.db | 44 |
| [`paper_recovery_state`](#paper_recovery_state) | [learning/tracking/recovery.py](../learning/tracking/recovery.py) | lần chạy đầu | learning.db | 7 |
| [`paper_review_periods`](#paper_review_periods) | [learning/paper_lab/registry.py](../learning/paper_lab/registry.py) | lần chạy đầu | sổ đăng ký kỳ PAPER riêng | 8 |
| [`paper_rr_opportunities`](#paper_rr_opportunities) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 13 |
| [`paper_signal_decisions`](#paper_signal_decisions) | [learning/tracking/signal_clock.py](../learning/tracking/signal_clock.py) | LearningStore | learning.db | 28 |
| [`paper_trade_events`](#paper_trade_events) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 8 |
| [`paper_trades`](#paper_trades) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 141 |
| [`plan_evaluations`](#plan_evaluations) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 17 |
| [`rule_paper_v2_decisions`](#rule_paper_v2_decisions) | [learning/research/rule_paper.py](../learning/research/rule_paper.py) | lần chạy đầu | learning.db | 7 |
| [`rule_paper_v2_trials`](#rule_paper_v2_trials) | [learning/research/rule_paper.py](../learning/research/rule_paper.py) | lần chạy đầu | learning.db | 6 |
| [`scalp_research_captures`](#scalp_research_captures) | [learning/research/scalp_research.py](../learning/research/scalp_research.py) | lần chạy đầu | learning.db | 5 |
| [`scalp_research_experiments`](#scalp_research_experiments) | [learning/research/scalp_research.py](../learning/research/scalp_research.py) | lần chạy đầu | learning.db | 6 |
| [`session_lab_experiments`](#session_lab_experiments) | [learning/labs/session_breakout.py](../learning/labs/session_breakout.py) | lần chạy đầu | learning.db | 4 |
| [`shadow_policies`](#shadow_policies) | [learning/governance/policy_registry.py](../learning/governance/policy_registry.py) | lần chạy đầu | learning.db | 5 |
| [`shadow_policy_events`](#shadow_policy_events) | [learning/governance/policy_registry.py](../learning/governance/policy_registry.py) | lần chạy đầu | learning.db | 6 |
| [`shadow_policy_pairs`](#shadow_policy_pairs) | [learning/governance/policy_registry.py](../learning/governance/policy_registry.py) | lần chạy đầu | learning.db | 14 |
| [`shadow_policy_state`](#shadow_policy_state) | [learning/governance/policy_registry.py](../learning/governance/policy_registry.py) | lần chạy đầu | learning.db | 11 |
| [`shadow_registry`](#shadow_registry) | [learning/training/model_bundles.py](../learning/training/model_bundles.py) | lần chạy đầu | `<ECONOMIC_ACTIVE_FILL_MODEL_PATH>.registry.sqlite3` | 2 |
| [`shadow_registry_events`](#shadow_registry_events) | [learning/training/model_bundles.py](../learning/training/model_bundles.py) | lần chạy đầu | `<ECONOMIC_ACTIVE_FILL_MODEL_PATH>.registry.sqlite3` | 4 |
| [`signal_samples`](#signal_samples) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 61 |
| [`system_events`](#system_events) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 7 |
| [`tp1_odds_watch`](#tp1_odds_watch) | [learning/evaluation/tp1_odds.py](../learning/evaluation/tp1_odds.py) | lần chạy đầu | learning.db | 9 |
| [`trade_memory`](#trade_memory) | [ai/memory/trade_memory.py](../ai/memory/trade_memory.py) | lần chạy đầu | chỉ trong bộ nhớ, trừ khi truyền `db_path` | 11 |
| [`training_jobs`](#training_jobs) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 12 |
| [`wave_scan_intervals`](#wave_scan_intervals) | [learning/storage/schema.py](../learning/storage/schema.py) | LearningStore | learning.db | 4 |

## Cột

### adaptive_cycles

**`scope`**, **`day`**, `started_at_ms`, `status`, `report_json`

### bars

**`exchange`**, **`symbol`**, **`timeframe`**, **`event_time_ms`**, `open`, `high`, `low`, `close`, `volume`, `ingested_at_ms`

### contract_lifecycle

**`exchange`**, **`symbol`**, **`source`**, `listed_at_ms`, `delisted_at_ms`, `contract_status`, `first_observed_at_ms`, `observed_at_ms`

### contract_settlements

**`exchange`**, **`symbol`**, `settled_at_ms`, `settlement_price`, **`source`**, `method`, `detail_json`, `recorded_at_ms`

### deribit_dvol_bars

**`currency`**, **`resolution_s`**, **`event_time_ms`**, `open`, `high`, `low`, `close`, `ingested_at_ms`

### derivatives_metrics

**`exchange`**, **`symbol`**, **`event_time_ms`**, `open_interest`, `open_interest_value`, `top_trader_account_ratio`, `top_trader_position_ratio`, `global_account_ratio`, `taker_buy_sell_ratio`, `ingested_at_ms`

### display_candles

**`exchange`**, **`symbol`**, **`timeframe`**, **`event_time_ms`**, `open`, `high`, `low`, `close`, `volume`, `observed_at_ms`, `closed`, `source`

### display_equity

**`account_id`**, **`event_time_ms`**, `equity_usdt`

### economic_drift_state

**`scope`**, `reference_json`, `state_json`, `updated_at_ms`

### economic_refresh_attempts

**`attempt_id`**, `registry_key`, `scope`, `evidence_id`, `started_at_ms`, `finished_at_ms`, `status`, `result_json`

### feedback_cursors

**`strategy_version`**, `last_label_id`

### feedback_labels

**`label_id`**, `prediction_id`, `target`, `value`, `available_at_ms`, `recorded_at_ms`, `provenance`

### feedback_predictions

**`prediction_id`**, `strategy_version`, `policy_version`, `source`, `paper_trade_id`, `exchange`, `symbol`, `side`, `signal_time_ms`, `recorded_at_ms`, `horizon_end_ms`, `model_run_id`, `forecast_status`, `snapshot_json`

### feedback_progress

**`prediction_id`**, `status`, `next_check_ms`, `last_checked_ms`, `reason`

### feedback_selection_batches

**`batch_id`**, `strategy_version`, `policy_version`, `exchange`, `signal_time_ms`, `recorded_at_ms`, `summary_json`

### feedback_statistics

**`strategy_version`**, **`policy_version`**, **`source`**, **`model_run_id`**, **`regime_version`**, **`regime`**, **`target`**, `n`, `sum_value`, `prediction_n`, `sum_prediction`, `squared_error`, `absolute_error`, `last_label_id`

### funding_conflicts

**`exchange`**, **`symbol`**, **`funding_time_ms`**, **`kind`**, `detail_json`, `recorded_at_ms`

### funding_interval_observations

**`exchange`**, **`symbol`**, **`funding_time_ms`**, **`source`**, `interval_hours`, `recorded_at_ms`

### funding_mark_supplements

**`exchange`**, **`symbol`**, **`funding_time_ms`**, **`source`**, `mark_price`, `known_at_ms`

### funding_rates

**`exchange`**, **`symbol`**, **`funding_time_ms`**, `funding_rate`, `mark_price`, `ingested_at_ms`

### learning_efficacy_runs

**`run_id`**, `strategy_version`, `policy_version`, `target_version`, `generated_at_ms`, `report_json`

### learning_metadata

**`key`**, `value`, `updated_at_ms`

### liquidity_snapshots

**`exchange`**, **`symbol`**, **`observed_at_ms`**, `mid_price`, `best_bid`, `best_ask`, `spread_bps`, `bid_notional`, `ask_notional`, `imbalance`, `bid_wall_price`, `bid_wall_notional`, `ask_wall_price`, `ask_wall_notional`, `ingested_at_ms`

### live_prices

**`exchange`**, **`contract`**, `price`, `event_ms`, `received_ms`, `source`

### macro_correlation_runs

**`run_id`**, `as_of_ms`, `computed_at_ms`, `report_json`

### macro_correlations

**`run_id`**, **`exchange`**, **`coin`**, **`asset`**, **`source_id`**, **`window_days`**, **`period_end`**, `pairs`, `correlation`, `available_at_ms`

### macro_daily_vintages

**`asset`**, **`source_id`**, **`session_date`**, `close`, **`observed_at_ms`**, `source_json`

### mark_price_bars

**`exchange`**, **`symbol`**, **`timeframe`**, **`event_time_ms`**, `open`, `high`, `low`, `close`, `ingested_at_ms`

### market_router_decisions

**`decision_id`**, `decision_time_ms`, `captured_at_ms`, `source`, `payload_json`

### market_router_links

**`decision_id`**, **`candidate_id`**

### market_router_opportunities

**`candidate_id`**, `signal_time_ms`, `captured_at_ms`, `payload_json`

### market_router_state

**`singleton`**, `payload_json`

### model_runs

**`run_id`**, `created_at_ms`, `strategy_version`, `sample_count`, `train_end_ms`, `test_start_ms`, `test_end_ms`, `feature_json`, `metrics_json`, `model_path`, `promoted`, `decision_reason`

### observations

**`kind`**, **`id`**, `stamp`, `payload`

### outcome_factory_cursors

**`factory_version`**, **`strategy_version`**, **`exchange`**, **`symbol`**, **`label_timeframe`**, `last_event_time_ms`, `examined_events`, `samples_upserted`, `plans_created`, `last_status`, `updated_at_ms`

### paper_account_ledger

**`entry_id`**, `account_id`, `strategy`, `trial_id`, `paper_trade_id`, `kind`, `leg`, `source`, `occurred_at_ms`, `known_at_ms`, `side`, `quantity`, `price`, `amount_usdt`, `unit`, `version`, `reverses_entry_id`, `metadata_json`

### paper_accounts

**`account_id`**, `currency`, `initial_balance_usdt`, `realized_balance_usdt`, `started_at_ms`, `updated_at_ms`

### paper_circuit_breaker_audit

**`audit_id`**, `account_id`, `event_time_ms`, `old_state`, `new_state`, `reasons_json`, `equity_usdt`, `drawdown_pct`, `consecutive_losses`, `details_json`, `created_at_ms`

### paper_equity_peak_evidence

**`account_id`**, **`observed_at_ms`**, `equity_usdt`, `reason`, `created_at_ms`

### paper_equity_peaks

**`account_id`**, **`observed_at_ms`**, `equity_usdt`

### paper_equity_step_marks

**`account_id`**, **`observe_at_ms`**, `created_at_ms`

### paper_fill_markouts

**`paper_trade_id`**, **`leg`**, **`fill_time_ms`**, **`horizon_ms`**, `symbol`, `side`, `order_direction`, `fill_price`, `quote_time_ms`, `mid_price`, `markout_bps`, `status`, `version`

### paper_intrabar_alerts

**`alert_id`**, `paper_trade_id`, `alert_type`, `candle_open_ms`, `observed_at_ms`, `high`, `low`, `mark_price`, `state`, `resolved_at_ms`, `resolution_event_type`, `metadata_json`, `created_at_ms`, `updated_at_ms`

### paper_portfolio_events

**`event_id`**, `account_id`, `paper_trade_id`, `event_type`, `event_time_ms`, `amount_usdt`, `balance_after_usdt`, `metadata_json`, `created_at_ms`

### paper_portfolio_positions

**`account_id`**, **`paper_trade_id`**, `symbol`, `side`, `allocation_status`, `opened_at_ms`, `equity_at_open_usdt`, `risk_fraction`, `margin_fraction`, `risk_budget_usdt`, `actual_risk_usdt`, `max_leverage`, `leverage_source`, `margin_usdt`, `notional_usdt`, `quantity`, `requested_notional_usdt`, `requested_quantity`, `filled_contracts`, `execution_status`, `execution_reason`, `execution_fill_fraction`, `execution_json`, `circuit_breaker_status`, `circuit_breaker_json`, `entry_price`, `stop_loss`, `tracker_exit_status`, `closed_at_ms`, `exit_price`, `gross_r`, `cost_r`, `net_r`, `gross_pnl_usdt`, `cost_usdt`, `net_pnl_usdt`, `balance_after_usdt`, `risk_gate_status`, `correlation_cluster_size`, `correlation_cluster_json`, `portfolio_risk_status`, `portfolio_risk_json`, `created_at_ms`, `updated_at_ms`

### paper_recovery_state

**`paper_trade_id`**, `checked_at_ms`, `next_retry_ms`, `expected_ms`, `attempts`, `last_result`, `new_bars`

### paper_review_periods

**`digest`**, `start_ms`, `end_ms`, `plan`, `evidence`, `attempt`, `lease_until`, `result`

### paper_rr_opportunities

**`intent_id`**, `signal_time_ms`, `signal_decided_at_ms`, `exchange`, `symbol`, `side`, `timeframe`, `strategy_type`, `strategy_version`, `policy_version`, `outcome`, `reason`, `snapshot_json`

### paper_signal_decisions

**`intent_id`**, **`signal_decided_at_ms`**, `exchange`, `symbol`, `side`, `strategy_version`, `policy_version`, `trading_mode`, `feature_available_at_ms`, `signal_age_ms`, `clock_status`, `outcome`, `reason`, `paper_trade_id`, `version`, `strategy_type`, `source`, `signal_rank`, `ranked_count`, `fine_1m_close_ms`, `fine_5m_close_ms`, `fine_age_ms`, `fine_clock_status`, `fine_data_cutoff_ms`, `swing_cutoff_ms`, `swing_close_ms`, `swing_bar_status`, `swing_timeframe`

### paper_trade_events

**`event_id`**, `paper_trade_id`, `event_type`, `event_time_ms`, `price`, `r_multiple`, `metadata_json`, `created_at_ms`

### paper_trades

**`paper_trade_id`**, `exchange`, `symbol`, `timeframe`, `signal_time_ms`, `strategy_version`, `policy_version`, `tracking_horizon_bars`, `require_retest_confirmation`, `entry_expiry_bars`, `confirmation_max_bars`, `partial_tp_r`, `partial_tp_fraction`, `break_even_trigger_r`, `time_stop_bars`, `time_stop_min_mfe_r`, `side`, `entry_low`, `entry_high`, `planned_entry`, `stop_loss`, `take_profit_1`, `take_profit_2`, `current_price_at_signal`, `atr_at_signal`, `setup_score`, `setup_grade`, `total_score`, `verdict`, `feature_json`, `regime_version`, `market_regime`, `trend_regime`, `volatility_regime`, `regime_quality`, `funding_rate`, `funding_rate_mean`, `funding_interval_hours`, `next_funding_time_ms`, `mark_index_basis_pct`, `funding_cost_pct`, `funding_adjusted_rr1`, `best_bid_at_signal`, `best_ask_at_signal`, `spread_bps_at_signal`, `order_book_observed_at_ms`, `bid_depth_notional_at_signal`, `ask_depth_notional_at_signal`, `order_book_imbalance_at_signal`, `order_book_imbalance_common_at_signal`, `depth_ladder_json`, `entry_fill_model`, `entry_fill_json`, `liquidity_persistence_json`, `exchange_rules_json`, `economic_target_version`, `economic_model_run_id`, `economic_fill_probability`, `economic_profit_probability`, `economic_expected_net_r`, `economic_prediction_mode`, `status`, `entry_touch_time_ms`, `confirmation_time_ms`, `fill_time_ms`, `actual_entry_price`, `partial_time_ms`, `exit_time_ms`, `exit_price`, `wait_bars`, `holding_bars`, `mfe_pct`, `mae_pct`, `mfe_r`, `mae_r`, `gross_r`, `cost_r`, `net_r`, `realized_funding_rate_sum_long`, `last_mark_price`, `live_mark_price`, `live_mark_time_ms`, `live_mark_source`, `max_leverage_at_signal`, `active_stop`, `break_even_armed`, `data_gap_expected_ms`, `data_gap_detected_at_ms`, `data_gap_repair_attempts`, `data_gap_recovered_at_ms`, `fill_audit_status`, `fill_audit_observed_at_ms`, `fill_audit_latency_ms`, `fill_audit_best_bid`, `fill_audit_best_ask`, `fill_audit_spread_bps`, `fill_audit_bid_depth_notional`, `fill_audit_ask_depth_notional`, `fill_audit_imbalance`, `fill_audit_execution_json`, `fill_audit_attempts`, `fill_audit_last_attempt_ms`, `strategy_type`, `dca_count`, `dca_last_time_ms`, `dca_last_price`, `dca_avg_entry_price`, `dca_total_risk_multiplier`, `last_evaluated_ms`, `created_at_ms`, `updated_at_ms`, `live_execution_time_ms`, `live_execution_sequence`, `execution_model`, `partial_exit_price`, `partial_realized_r`, `exit_policy_version`, `partial_fraction_applied`, `entry_quantity`, `partial_exit_quantity`, `remaining_quantity`, `partial_rounding_reason`, `exit_target_level`, `decision_funding_cost_pct`, `decision_snapshot_version`, `decision_spread_bps`, `decision_bid_depth`, `decision_ask_depth`, `terminal_at_ms`, `terminal_known_at_ms`, `feature_available_at_ms`, `signal_decided_at_ms`, `fill_eligible_at_ms`, `wave_context_json`, `signal_clock_status`, `signal_age_ms`, `fine_1m_close_ms`, `fine_5m_close_ms`, `fine_age_ms`, `fine_clock_status`, `fine_data_cutoff_ms`

### plan_evaluations

**`sample_id`**, **`policy_version`**, `plan_status`, `plan_r_multiple`, `fill_time_ms`, `actual_entry_price`, `entry_touch_time_ms`, `confirmation_time_ms`, `partial_time_ms`, `wait_bars`, `holding_bars`, `mfe_pct`, `mae_pct`, `mfe_r`, `mae_r`, `outcome_time_ms`, `evaluated_at_ms`

### rule_paper_v2_decisions

**`trial_id`**, **`signal_bar_ms`**, **`symbol`**, `weight`, `signal_ready_ms`, `decision_ms`, `fill_due_ms`

### rule_paper_v2_trials

**`trial_id`**, `version`, `config_json`, `config_hash`, `start_ms`, `created_at_ms`

### scalp_research_captures

**`scope`**, **`epoch`**, **`trade_id`**, `captured_at_ms`, `snapshot_json`

### scalp_research_experiments

**`scope`**, **`epoch`**, `created_at_ms`, `state_json`, `report_json`, `forward_json`

### session_lab_experiments

**`experiment_key`**, `selected_at_ms`, `state_json`, `report_json`

### shadow_policies

**`policy_id`**, `strategy`, `name`, `payload_json`, `created_at_ms`

### shadow_policy_events

**`event_id`**, `strategy`, `event_type`, `event_time_ms`, `epoch`, `details_json`

### shadow_policy_pairs

**`strategy`**, **`epoch`**, **`paper_trade_id`**, `baseline_id`, `candidate_id`, `assigned_id`, `signal_time_ms`, `mature_at_ms`, `plan_json`, `regime`, `status`, `baseline_json`, `candidate_json`, `evaluated_at_ms`

### shadow_policy_state

**`strategy`**, `source_policy_version`, `champion_id`, `challenger_id`, `previous_id`, `phase`, `epoch`, `phase_started_at_ms`, `gates_json`, `regime_json`, `updated_at_ms`

### shadow_registry

**`id`**, `state_json`

### shadow_registry_events

**`id`**, `at_ms`, `reason`, `state_json`

### signal_samples

**`sample_id`**, `exchange`, `symbol`, `timeframe`, `event_time_ms`, `strategy_version`, `sample_source`, `research_only`, `plan_policy_version`, `feature_json`, `regime_version`, `market_regime`, `trend_regime`, `volatility_regime`, `regime_quality`, `total_score`, `verdict`, `current_price`, `atr`, `side`, `entry_low`, `entry_high`, `entry_price`, `stop_loss`, `take_profit_1`, `setup_score`, `actionable`, `funding_rate`, `funding_rate_mean`, `funding_interval_hours`, `next_funding_time_ms`, `mark_index_basis_pct`, `funding_cost_pct`, `funding_adjusted_rr1`, `label`, `label_quality`, `label_status`, `label_resolved_at_ms`, `sample_weight`, `future_return_pct`, `realized_return_pct`, `mfe_pct`, `mae_pct`, `plan_status`, `plan_r_multiple`, `fill_time_ms`, `actual_entry_price`, `entry_touch_time_ms`, `confirmation_time_ms`, `partial_time_ms`, `wait_bars`, `holding_bars`, `mfe_r`, `mae_r`, `outcome_time_ms`, `plan_outcome_time_ms`, `created_at_ms`, `feature_schema_version`, `feature_missing_json`, `plan_policy_json`, `plan_decided_at_ms`

### system_events

**`id`**, `event_type`, `source`, `correlation_id`, `payload_json`, `timestamp_ms`, `created_at`

### tp1_odds_watch

**`paper_trade_id`**, **`version`**, `signal_time_ms`, `computed_at_ms`, `status`, `p_tp1_first`, `p_sl_first`, `p_neither`, `detail_json`

### trade_memory

**`trade_id`**, `symbol`, `direction`, `regime`, `entry_price`, `exit_price`, `pnl_r`, `outcome`, `duration_bars`, `feature_vector`, `created_at`

### training_jobs

**`job_id`**, `job_type`, `scheduled_for_ms`, `trigger_source`, `status`, `attempt_count`, `started_at_ms`, `finished_at_ms`, `result_json`, `error_message`, `created_at_ms`, `updated_at_ms`

### wave_scan_intervals

**`exchange`**, **`strategy`**, **`policy`**, **`bucket_ms`**

# Đổi đường dẫn import Python

Các lệnh khởi động cũ vẫn chạy từ thư mục gốc. Bảng này dành cho script riêng, notebook, plugin và kiểm thử gọi trực tiếp mô-đun nội bộ. Đổi cả chuỗi truyền cho `patch()` hoặc `import_module()` nếu có. Tên trong bảng dùng cú pháp Python. Bấm vào tên mới để mở mã nguồn.

Ví dụ khi script cần lớp quét tín hiệu và hàm tính tương quan, dùng hai dòng sau.

```python
from scanner.core import ScannerCore
from market.correlation import compute_correlation
```

Các tên `data_collector`, `notifier`, `predictor_model` và `market_correlation` vẫn dùng được. Hai tên đầu đã chuyển thành package. Hệ thống tiếp tục cung cấp `LearningStore` qua `from learning import LearningStore`.

## Quét và theo dõi sức khỏe

| Import cũ | Import hiện tại |
| --- | --- |
| `scalp_engine` | [`scanner.scalp_engine`](../scanner/scalp_engine.py) |
| `scalp_execution` | [`scanner.scalp_execution`](../scanner/scalp_execution.py) |
| `scanner_core` | [`scanner.core`](../scanner/core.py) |
| `scanner_health` | [`scanner.health`](../scanner/health.py) |

## Thu thập dữ liệu

| Import cũ | Import hiện tại |
| --- | --- |
| `_collector_bundle` | [`data_collector.bundle`](../data_collector/bundle.py) |
| `_collector_candles` | [`data_collector.candles`](../data_collector/candles.py) |
| `_collector_derivatives` | [`data_collector.derivatives`](../data_collector/derivatives.py) |
| `_collector_metadata` | [`data_collector.metadata`](../data_collector/metadata.py) |
| `_collector_models` | [`data_collector.models`](../data_collector/models.py) |
| `_collector_universe` | [`data_collector.universe`](../data_collector/universe.py) |
| `data_collector` | [`data_collector`](../data_collector/__init__.py) |

## Phân tích thị trường

| Import cũ | Import hiện tại |
| --- | --- |
| `deribit_dvol` | [`market.deribit_dvol`](../market/deribit_dvol.py) |
| `derivative_observer` | [`market.derivative_observer`](../market/derivative_observer.py) |
| `liquidity_engine` | [`market.liquidity`](../market/liquidity.py) |
| `live_prices` | [`market.live_prices`](../market/live_prices.py) |
| `macro_correlation` | [`market.macro_correlation`](../market/macro_correlation.py) |
| `market_correlation` | [`market.correlation`](../market/correlation.py) |
| `market_data` | [`market.capitalization`](../market/capitalization.py) |
| `news_monitor` | [`market.news`](../market/news.py) |
| `price_projection` | [`market.projection`](../market/projection.py) |
| `sentiment_analyzer` | [`market.sentiment`](../market/sentiment.py) |
| `ta_engine` | [`market.technical`](../market/technical.py) |
| `taker_flow` | [`market.taker_flow`](../market/taker_flow.py) |
| `volume_profile` | [`market.volume_profile`](../market/volume_profile.py) |

## Thông báo

| Import cũ | Import hiện tại |
| --- | --- |
| `_notifier_formatters` | [`notifier.formatters`](../notifier/formatters.py) |
| `_notifier_payloads` | [`notifier.payloads`](../notifier/payloads.py) |
| `_notifier_transport` | [`notifier.transport`](../notifier/transport.py) |
| `notifier` | [`notifier`](../notifier/__init__.py) |

## Lưu trữ

| Import cũ | Import hiện tại |
| --- | --- |
| `learning._store_cursors` | [`learning.storage.cursors`](../learning/storage/cursors.py) |
| `learning._store_datasets` | [`learning.storage.datasets`](../learning/storage/datasets.py) |
| `learning._store_helpers` | [`learning.storage.helpers`](../learning/storage/helpers.py) |
| `learning._store_jobs` | [`learning.storage.jobs`](../learning/storage/jobs.py) |
| `learning._store_market_data` | [`learning.storage.market_data`](../learning/storage/market_data.py) |
| `learning._store_schema` | [`learning.storage.schema`](../learning/storage/schema.py) |
| `learning._store_signals` | [`learning.storage.signals`](../learning/storage/signals.py) |

## Nguồn và phiên bản dữ liệu

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.binance_vision` | [`learning.sources.binance_vision`](../learning/sources/binance_vision.py) |
| `learning.contract_identity` | [`learning.sources.contract_identity`](../learning/sources/contract_identity.py) |
| `learning.data_archive` | [`learning.sources.archive`](../learning/sources/archive.py) |
| `learning.dataset_identity` | [`learning.sources.dataset_identity`](../learning/sources/dataset_identity.py) |
| `learning.funding_schedule` | [`learning.sources.funding_schedule`](../learning/sources/funding_schedule.py) |

## Ghi nhận và phát lại phiên

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.market_observations` | [`learning.capture.market_observations`](../learning/capture/market_observations.py) |
| `learning.market_observatory` | [`learning.capture.market_observatory`](../learning/capture/market_observatory.py) |
| `learning.market_producers` | [`learning.capture.market_producers`](../learning/capture/market_producers.py) |
| `learning.market_router` | [`learning.capture.market_router`](../learning/capture/market_router.py) |
| `learning.market_session` | [`learning.capture.market_session`](../learning/capture/market_session.py) |
| `learning.session_replay` | [`learning.capture.session_replay`](../learning/capture/session_replay.py) |

## Đặc trưng

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.candle_context` | [`learning.features.candle_context`](../learning/features/candle_context.py) |
| `learning.crowd_sentiment` | [`learning.features.crowd_sentiment`](../learning/features/crowd_sentiment.py) |
| `learning.derivatives_features` | [`learning.features.derivatives`](../learning/features/derivatives.py) |
| `learning.feature_store` | [`learning.features.store`](../learning/features/store.py) |
| `learning.kronos_features` | [`learning.features.kronos`](../learning/features/kronos.py) |
| `learning.session_features` | [`learning.features.session`](../learning/features/session.py) |

## Danh mục và quản lý vốn

| Import cũ | Import hiện tại |
| --- | --- |
| `learning._portfolio_enrichment` | [`learning.portfolio.enrichment`](../learning/portfolio/enrichment.py) |
| `learning._portfolio_equity` | [`learning.portfolio.equity`](../learning/portfolio/equity.py) |
| `learning._portfolio_execution` | [`learning.portfolio.execution`](../learning/portfolio/execution.py) |
| `learning._portfolio_helpers` | [`learning.portfolio.helpers`](../learning/portfolio/helpers.py) |
| `learning._portfolio_reporting` | [`learning.portfolio.reporting`](../learning/portfolio/reporting.py) |
| `learning._portfolio_risk_gates` | [`learning.portfolio.risk_gates`](../learning/portfolio/risk_gates.py) |
| `learning._portfolio_schema` | [`learning.portfolio.schema`](../learning/portfolio/schema.py) |
| `learning._portfolio_sizing` | [`learning.portfolio.sizing`](../learning/portfolio/sizing.py) |
| `learning.account_ledger` | [`learning.portfolio.account_ledger`](../learning/portfolio/account_ledger.py) |
| `learning.capital_eligibility` | [`learning.portfolio.capital_eligibility`](../learning/portfolio/capital_eligibility.py) |
| `learning.fill_fees` | [`learning.portfolio.fill_fees`](../learning/portfolio/fill_fees.py) |
| `learning.funding_settlement` | [`learning.portfolio.funding_settlement`](../learning/portfolio/funding_settlement.py) |
| `learning.margin_release` | [`learning.portfolio.margin_release`](../learning/portfolio/margin_release.py) |
| `learning.perpetual_risk` | [`learning.portfolio.perpetual_risk`](../learning/portfolio/perpetual_risk.py) |
| `learning.risk_exposure` | [`learning.portfolio.risk_exposure`](../learning/portfolio/risk_exposure.py) |
| `learning.stress_loss` | [`learning.portfolio.stress_loss`](../learning/portfolio/stress_loss.py) |

## Theo dõi lệnh mô phỏng

| Import cũ | Import hiện tại |
| --- | --- |
| `learning._book_walk_entry` | [`learning.tracking.book_walk_entry`](../learning/tracking/book_walk_entry.py) |
| `learning._candle_evaluation` | [`learning.tracking.candle_evaluation`](../learning/tracking/candle_evaluation.py) |
| `learning._execution_guard` | [`learning.tracking.execution_guard`](../learning/tracking/execution_guard.py) |
| `learning._intrabar_audit` | [`learning.tracking.intrabar_audit`](../learning/tracking/intrabar_audit.py) |
| `learning._live_matching` | [`learning.tracking.live_matching`](../learning/tracking/live_matching.py) |
| `learning._setup_registration` | [`learning.tracking.setup_registration`](../learning/tracking/setup_registration.py) |
| `learning._tracker_helpers` | [`learning.tracking.helpers`](../learning/tracking/helpers.py) |
| `learning._tracker_reporting` | [`learning.tracking.reporting`](../learning/tracking/reporting.py) |
| `learning.paper_dashboard` | [`learning.tracking.dashboard`](../learning/tracking/dashboard.py) |
| `learning.paper_recovery` | [`learning.tracking.recovery`](../learning/tracking/recovery.py) |
| `learning.paper_stability` | [`learning.tracking.stability`](../learning/tracking/stability.py) |
| `learning.signal_clock` | [`learning.tracking.signal_clock`](../learning/tracking/signal_clock.py) |

## Mô phỏng khớp lệnh

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.book_fill` | [`learning.execution.book_fill`](../learning/execution/book_fill.py) |
| `learning.execution_costs` | [`learning.execution.costs`](../learning/execution/costs.py) |
| `learning.execution_quotes` | [`learning.execution.quotes`](../learning/execution/quotes.py) |
| `learning.execution_replay` | [`learning.execution.replay`](../learning/execution/replay.py) |
| `learning.execution_simulator` | [`learning.execution.simulator`](../learning/execution/simulator.py) |
| `learning.fill_quality` | [`learning.execution.fill_quality`](../learning/execution/fill_quality.py) |
| `learning.markout` | [`learning.execution.markout`](../learning/execution/markout.py) |
| `learning.partial_exit` | [`learning.execution.partial_exit`](../learning/execution/partial_exit.py) |

## Huấn luyện

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.active_learning` | [`learning.training.active_learning`](../learning/training/active_learning.py) |
| `learning.adaptive_cycle` | [`learning.training.adaptive_cycle`](../learning/training/adaptive_cycle.py) |
| `learning.feedback` | [`learning.training.feedback`](../learning/training/feedback.py) |
| `learning.feedback_store` | [`learning.training.feedback_store`](../learning/training/feedback_store.py) |
| `learning.meta_label` | [`learning.training.meta_label`](../learning/training/meta_label.py) |
| `learning.model_bundles` | [`learning.training.model_bundles`](../learning/training/model_bundles.py) |
| `learning.outcome_factory` | [`learning.training.outcome_factory`](../learning/training/outcome_factory.py) |
| `learning.regime_calibration` | [`learning.training.regime_calibration`](../learning/training/regime_calibration.py) |
| `learning.training_jobs` | [`learning.training.jobs`](../learning/training/jobs.py) |

## Chi phí và hiệu quả kinh tế

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.economic_drift` | [`learning.economics.drift`](../learning/economics/drift.py) |
| `learning.economic_evidence` | [`learning.economics.evidence`](../learning/economics/evidence.py) |
| `learning.economic_payoff` | [`learning.economics.payoff`](../learning/economics/payoff.py) |

## Đánh giá

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.confluence_audit` | [`learning.evaluation.confluence_audit`](../learning/evaluation/confluence_audit.py) |
| `learning.feedback_evaluation` | [`learning.evaluation.feedback`](../learning/evaluation/feedback.py) |
| `learning.lookahead_audit` | [`learning.evaluation.lookahead_audit`](../learning/evaluation/lookahead_audit.py) |
| `learning.outcome_analyzer` | [`learning.evaluation.outcome_analyzer`](../learning/evaluation/outcome_analyzer.py) |
| `learning.probability_evaluation` | [`learning.evaluation.probability`](../learning/evaluation/probability.py) |
| `learning.regime_evaluation` | [`learning.evaluation.regime`](../learning/evaluation/regime.py) |
| `learning.robustness` | [`learning.evaluation.robustness`](../learning/evaluation/robustness.py) |

## Nghiên cứu

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.capital_efficiency` | [`learning.research.capital_efficiency`](../learning/research/capital_efficiency.py) |
| `learning.capital_levels` | [`learning.research.capital_levels`](../learning/research/capital_levels.py) |
| `learning.economic_portfolio` | [`learning.research.economic_portfolio`](../learning/research/economic_portfolio.py) |
| `learning.experiment_matrix` | [`learning.research.experiment_matrix`](../learning/research/experiment_matrix.py) |
| `learning.opportunity_accounting` | [`learning.research.opportunity_accounting`](../learning/research/opportunity_accounting.py) |
| `learning.opportunity_ranking` | [`learning.research.opportunity_ranking`](../learning/research/opportunity_ranking.py) |
| `learning.replay_policy` | [`learning.research.replay_policy`](../learning/research/replay_policy.py) |
| `learning.research_cohort` | [`learning.research.cohort`](../learning/research/cohort.py) |
| `learning.research_report` | [`learning.research.report`](../learning/research/report.py) |
| `learning.rule_paper` | [`learning.research.rule_paper`](../learning/research/rule_paper.py) |
| `learning.rule_portfolio` | [`learning.research.rule_portfolio`](../learning/research/rule_portfolio.py) |
| `learning.scalp_observation` | [`learning.research.scalp_observation`](../learning/research/scalp_observation.py) |
| `learning.scalp_research` | [`learning.research.scalp_research`](../learning/research/scalp_research.py) |
| `learning.shadow_walk` | [`learning.research.shadow_walk`](../learning/research/shadow_walk.py) |
| `learning.trend_research` | [`learning.research.trend_research`](../learning/research/trend_research.py) |

## Thử nghiệm

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.entry_policy_lab` | [`learning.labs.entry_policy`](../learning/labs/entry_policy.py) |
| `learning.execution_lab` | [`learning.labs.execution`](../learning/labs/execution.py) |
| `learning.exit_policy_lab` | [`learning.labs.exit_policy`](../learning/labs/exit_policy.py) |
| `learning.lab_lifecycle` | [`learning.labs.lifecycle`](../learning/labs/lifecycle.py) |
| `learning.session_breakout_lab` | [`learning.labs.session_breakout`](../learning/labs/session_breakout.py) |

## Quản lý phiên bản và quyết định

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.decision_gate` | [`learning.governance.decision_gate`](../learning/governance/decision_gate.py) |
| `learning.governance_kernel` | [`learning.governance.kernel`](../learning/governance/kernel.py) |
| `learning.model_governance` | [`learning.governance.model_governance`](../learning/governance/model_governance.py) |
| `learning.policy_governance` | [`learning.governance.policy_governance`](../learning/governance/policy_governance.py) |
| `learning.policy_registry` | [`learning.governance.policy_registry`](../learning/governance/policy_registry.py) |

## WAVE

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.optimizer_entry` | [`learning.wave.optimizer.entry`](../learning/wave/optimizer/entry.py) |
| `learning.optimizer_guard` | [`learning.wave.optimizer.guard`](../learning/wave/optimizer/guard.py) |
| `learning.optimizer_regime` | [`learning.wave.optimizer.regime`](../learning/wave/optimizer/regime.py) |
| `learning.optimizer_stops` | [`learning.wave.optimizer.stops`](../learning/wave/optimizer/stops.py) |
| `learning.optimizer_targets` | [`learning.wave.optimizer.targets`](../learning/wave/optimizer/targets.py) |
| `learning.wave_book` | [`learning.wave.book`](../learning/wave/book.py) |
| `learning.wave_entry` | [`learning.wave.entry`](../learning/wave/entry.py) |
| `learning.wave_health` | [`learning.wave.health`](../learning/wave/health.py) |
| `learning.wave_metrics` | [`learning.wave.metrics`](../learning/wave/metrics.py) |
| `learning.wave_replay` | [`learning.wave.replay`](../learning/wave/replay.py) |
| `learning.wave_risk` | [`learning.wave.risk`](../learning/wave/risk.py) |
| `learning.wave_snapshot` | [`learning.wave.snapshot`](../learning/wave/snapshot.py) |
| `learning.wave_training` | [`learning.wave.training`](../learning/wave/training.py) |

## Mô-đun rời trong learning

Trừ `learning.tp1_odds`, tên cũ trong bảng này vẫn trỏ tới đúng mô-đun mới, nên `import`, `patch()` và `python -m learning.<tên cũ>` tiếp tục chạy. Mã mới nên dùng tên hiện tại.

| Import cũ | Import hiện tại |
| --- | --- |
| `learning.contract_settlement` | [`learning.portfolio.contract_settlement`](../learning/portfolio/contract_settlement.py) |
| `learning.cost_attribution` | [`learning.evaluation.cost_attribution`](../learning/evaluation/cost_attribution.py) |
| `learning.data_quality` | [`learning.storage.data_quality`](../learning/storage/data_quality.py) |
| `learning.execution_tape` | [`learning.execution.execution_tape`](../learning/execution/execution_tape.py) |
| `learning.historical` | [`learning.sources.historical`](../learning/sources/historical.py) |
| `learning.overview` | [`learning.cli.overview`](../learning/cli/overview.py) |
| `learning.paper_backtest_reconcile` | [`learning.research.paper_backtest_reconcile`](../learning/research/paper_backtest_reconcile.py) |
| `learning.paper_vps_audit` | [`learning.evaluation.paper_vps_audit`](../learning/evaluation/paper_vps_audit.py) |
| `learning.replay_inputs` | [`learning.capture.replay_inputs`](../learning/capture/replay_inputs.py) |
| `learning.stop_cost_audit` | [`learning.evaluation.stop_cost_audit`](../learning/evaluation/stop_cost_audit.py) |
| `learning.tp1_odds` | [`learning.evaluation.tp1_odds`](../learning/evaluation/tp1_odds.py), tên cũ đã bỏ vì chỉ CLI được đọc |
| `learning.trade_lifecycle` | [`learning.tracking.trade_lifecycle`](../learning/tracking/trade_lifecycle.py) |
| `learning.us_sessions` | [`learning.labs.us_sessions`](../learning/labs/us_sessions.py) |

## Script công cụ

Các công cụ chạy tay đã chuyển vào [scripts](../scripts/). Chúng tự tìm thư mục dự án, nên chạy được từ bất kỳ thư mục nào.

| Lệnh cũ | Lệnh hiện tại |
| --- | --- |
| `python check_exchange_pairs.py` | `python scripts/check_exchange_pairs.py` |
| `python kiem_tra_wave.py` | `python scripts/kiem_tra_wave.py` |
| `python test_ntfy.py` | `python scripts/test_ntfy.py` |
| `.\upgrade_realtime_v3.ps1` | `.\scripts\upgrade_realtime_v3.ps1` |
| `python ops/_diag_paper.py` | `python scripts/diag_paper.py`, chỉ đọc và dùng `LEARNING_DB_PATH` |
| `python ops/_diag_log.py <log>` | `python scripts/diag_log.py <log>` |
| (mới) | `python scripts/schema_map.py`, sinh [bảng SQLite](SQLITE_TABLES.md) |

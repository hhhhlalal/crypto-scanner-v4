---
type: architecture
created: 2026-09-24
updated: 2026-09-24
status: verified
---

# Crypto Scanner v4 — Authoritative Module Map

This document defines the structural boundaries, ownership, and dependency graph of the codebase.

## 1. Module Overview

| Module Layer | Primary Files | Responsibility & Boundaries | Upstream / Downstream |
|---|---|---|---|
| **Data Ingestion** | `data_collector.py` (Facade: `_collector_models.py`, `_collector_metadata.py`, `_collector_universe.py`, `_collector_candles.py`, `_collector_derivatives.py`, `_collector_bundle.py`), `market_data.py`, `live_prices.py` | Async market data collection via CCXT and REST endpoints; low-latency WebSocket live streaming (`LivePriceService`); user-selected focus watchlist filtering. | Downstream: TA Engine, Predictor Model, Paper Tracker |
| **Technical Analysis** | `ta_engine.py`, `volume_profile.py`, `price_projection.py` | CPU-bound indicator calculation; 11-vote consensus across 4 families; POC / Value Area / HVN liquidity levels. | Upstream: Data Ingestion. Downstream: Scanner Core, Predictor Model |
| **Liquidity & Derivatives** | `liquidity_engine.py`, `macro_correlation.py` (bao gồm `market_correlation.py` re-export shim) | Order book depth clustering (bid/ask clusters, imbalance); taker volume ratio; macro asset tracking (shadow mode) & BTC-altcoin cross-correlation. | Upstream: Data Ingestion. Downstream: Predictor Model |
| **News & Sentiment** | `sentiment_analyzer.py`, `news_monitor.py` | RSS catalyst parsing (free, keyless); Fear & Greed index; fast breaking news alerts. | Downstream: Scanner Core, Notifier |
| **Scoring & Trade Plan** | `predictor_model.py`, `scalp_engine.py` | Multi-factor scoring; funding-aware R:R adjustment; retest entry zone generation; setup grading (Grade A / B); Elder Triple Screen, Connors RSI-2, Fair Value Gap (FVG), Micro-VWAP std bands & Bounded Pullback / Trend Pyramiding DCA eligibility. | Upstream: TA, Liquidity, Sentiment. Downstream: Notifier, Learning Store |
| **Core Orchestration** | `scanner_core.py`, `main.py`, `scanner_health.py` | Scan cycle lifecycle; task pool dispatch; intrabar monitoring loop; health watchdog. | Orchestrates all modules |
| **Paper Simulation** | `learning/trade_lifecycle.py`, `learning/paper_portfolio.py` (Facade: `_portfolio_helpers.py`, `_portfolio_schema.py`, `_portfolio_equity.py`, `_portfolio_risk_gates.py`, `_portfolio_execution.py`, `_portfolio_reporting.py`, `_portfolio_enrichment.py`), `learning/paper_trade_tracker.py` (Facade: `_tracker_helpers.py`, `_setup_registration.py`, `_live_matching.py`, `_candle_evaluation.py`, `_intrabar_audit.py`, `_tracker_reporting.py`) | Causal trade state machine; instant real-time live price matching (entry fill, partial TP, break-even, stop loss); institutional safe DCA scale-in (`DCA_SCALE_IN`); 1% risk portfolio sizing; USDT ledger. | Upstream: Predictor Model, Live Prices. Downstream: Learning Store, Dashboard |
| **Machine Learning** | `learning/trainer.py`, `learning/regime.py`, `learning/meta_label.py`, `learning/economic_learning.py` | Purged Walk-Forward Cross-Validation; LightGBM binary classifier; probability calibration; regime classification; holdout promotion gates. | Upstream: Learning Store. Downstream: Model Registry |
| **Persistence Store** | `learning/store.py` (Facade: `_store_helpers.py`, `_store_schema.py`, `_store_market_data.py`, `_store_cursors.py`, `_store_signals.py`, `_store_datasets.py`, `_store_jobs.py`) | SQLite append-only storage (`bars`, `signal_samples`, `paper_trades`, `paper_portfolio_positions`); WAL mode + busy timeout; DCA tracking columns (`dca_count`, `dca_avg_entry_price`). | Shared database foundation |
| **User Presentation & ML Console** | `notifier.py` (Facade: `_notifier_formatters.py`, `_notifier_payloads.py`, `_notifier_transport.py`), `app_dashboard/*` | Push notifications via ntfy; ML Training Dashboard service and static UI mounted at `/ml` on unified web server (or standalone via `create_web_app`). | Upstream: Paper Portfolio, Learning Store |
| **Autonomous Agent & Unified Web** | `agent_wave_tracker.py`, `agent_web_app.py`, `training_app.py`, `agent_web/*` | User-driven Wave Tracker Agent CLI & Unified Web Dashboard (port 8766): interactive coin input with Gold/XAU support, real-time live ticker strip, autonomous Auto-Scalp & DCA background loop, live PnL reporting, trade error post-mortem, continuous feedback learning, and integrated ML Training Console (`/ml`). | Orchestrates ScannerCore, PaperPortfolio, FeedbackEngine, LivePriceService, DashboardService |
| **Core Event Bus & CQRS** | `core/event_bus.py`, `core/commands/*`, `core/queries/*` | Async pub/sub event bus với hybrid dispatching (inline vs background task); SQLite persistent audit (`system_events`); CQRS command mutation & query read models. | Decouples all layers (Price, Signal, Trade, Risk, AI) |
| **AI Brain Layer** | `ai/brain.py`, `ai/context_builder.py`, `ai/decision_engine.py`, `ai/safety_validator.py`, `ai/memory/trade_memory.py`, `ai/prompts/*` | LLM-powered decision making với structured JSON schema; multi-source context aggregation; sub-500ms RAG memory recall; non-bypassable rule-based safety validator với hard veto power (1% risk max, drawdown circuit breaker, bounded pullback limits); automatic fail-safe fallback to Rule Engine. | Upstream: Core Event Bus, TA, Liquidity, Macro. Downstream: Core CQRS Execution |
| **Full Autonomy & Feedback** | `ai/autonomous_loop.py`, `ai/self_improving_loop.py`, `ai/smart_alerts.py`, `config/system_config.py` | Vòng lặp tự vận hành 24/7 (24h soak-safe); tự học qua post-mortem review; auto-retrain trigger khi đủ 50 trades mới; hệ thống cảnh báo thông minh chống spam (<20 alerts/ngày); cấu hình tập trung v2 (`SystemConfig.from_env()`). | Upstream: AI Brain, Core Event Bus. Downstream: Notifier, Execution, Learning Store |



## 2. Invariant Architecture Constraints

1. **Zero Lookahead Bias**: No features or signals may be computed using unclosed candles or future prices.
2. **Database Single-Writer Protection**: All SQLite database access MUST pass through `LearningStore._connect()` with WAL mode and `PRAGMA busy_timeout=60000` to prevent locked transactions.
3. **Fail-Isolation**: If sentiment, news, or a single coin fails during a scan cycle, the core scanner MUST NOT crash; failures must be isolated.

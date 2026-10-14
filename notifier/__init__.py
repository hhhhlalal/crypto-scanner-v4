"""
notifier package
================
Formatting and sending scan results via ntfy HTTP push notifications & webhooks.
Submodules:
  - formatters: Formatting market news, movers, setups, and paper portfolio events
  - payloads: Dict serialization and WebhookNotifier
  - transport: NtfyNotifier HTTP transport, retries, and batch monitoring
"""

from __future__ import annotations

import sys

from .formatters import (
    _display_symbol,
    _fmt_funding_countdown,
    _fmt_large_number,
    _fmt_price,
    _format_mover_line,
    _format_scalp_line,
    _format_signal_line,
    _funding_regime_text,
    _rsi_str,
    _verdict_label,
    build_breaking_news_text,
    build_intrabar_alerts_text,
    build_market_news_text,
    build_movers_text,
    build_no_setup_text,
    build_paper_events_text,
    build_report_text,
    build_setup_text,
)
from .payloads import (
    WebhookNotifier,
    _breaking_news_to_dict,
    _mover_to_dict,
    _scalp_to_dict,
    _score_to_dict,
)
from .transport import (
    NtfyNotifier,
    _SetupSnapshot,
    _chunk_text,
    _delivery_batch,
    _observe_delivery,
)

from . import formatters, payloads, transport

# Backwards compatibility shims in sys.modules
sys.modules['_notifier_formatters'] = formatters
sys.modules['_notifier_payloads'] = payloads
sys.modules['_notifier_transport'] = transport

__all__ = [
    # Submodules
    "formatters",
    "payloads",
    "transport",
    # Classes
    "NtfyNotifier",
    "WebhookNotifier",
    # Main report builders
    "build_breaking_news_text",
    "build_intrabar_alerts_text",
    "build_market_news_text",
    "build_movers_text",
    "build_no_setup_text",
    "build_paper_events_text",
    "build_report_text",
    "build_setup_text",
    # Formatters
    "_display_symbol",
    "_fmt_funding_countdown",
    "_fmt_large_number",
    "_fmt_price",
    "_format_mover_line",
    "_format_scalp_line",
    "_format_signal_line",
    "_funding_regime_text",
    "_rsi_str",
    "_verdict_label",
    # Serializers
    "_breaking_news_to_dict",
    "_mover_to_dict",
    "_scalp_to_dict",
    "_score_to_dict",
    # Transport helpers
    "_SetupSnapshot",
    "_chunk_text",
    "_delivery_batch",
    "_observe_delivery",
]

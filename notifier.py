"""
notifier.py
===========
Định dạng và gửi kết quả quét qua ntfy (HTTP push notification, tùy chọn).
Facade mỏng bảo toàn 100% backward-compatibility:
  - _notifier_formatters: Định dạng tin tức, mover, setup, paper events
  - _notifier_payloads: Serializer dict và WebhookNotifier
  - _notifier_transport: NtfyNotifier HTTP transport, retry và batch monitor
"""

from __future__ import annotations

from _notifier_formatters import (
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
from _notifier_payloads import (
    WebhookNotifier,
    _breaking_news_to_dict,
    _mover_to_dict,
    _scalp_to_dict,
    _score_to_dict,
)
from _notifier_transport import (
    NtfyNotifier,
    _SetupSnapshot,
    _chunk_text,
    _delivery_batch,
    _observe_delivery,
)

__all__ = [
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

"""
AI Prompts Package.
System and user prompt templates for trade analysis, risk assessment, and post-mortem reviews.
"""

from ai.prompts.trade_analysis import build_trade_analysis_prompt
from ai.prompts.risk_assessment import build_risk_assessment_prompt
from ai.prompts.post_mortem import build_post_mortem_prompt

__all__ = [
    "build_trade_analysis_prompt",
    "build_risk_assessment_prompt",
    "build_post_mortem_prompt",
]

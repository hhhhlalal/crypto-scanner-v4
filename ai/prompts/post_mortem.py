"""
Post-Mortem Review Prompt Generator.
Builds prompts for post-trade reviews analyzing win/loss factors and model drift.
"""

import json
from typing import Any, Dict


SYSTEM_POST_MORTEM_INSTRUCTION = """You are a trading performance coach and quantitative researcher.
Review the completed trade outcome versus initial hypothesis. Identify whether the trade followed the plan,
encountered unexpected slippage/wicks, or if the initial setup was flawed.
Return ONLY valid JSON.
"""


def build_post_mortem_prompt(trade_summary: Dict[str, Any]) -> str:
    """Format completed trade data into a post-mortem review prompt."""
    return f"""{SYSTEM_POST_MORTEM_INSTRUCTION}

Completed Trade:
{json.dumps(trade_summary, indent=2)}

JSON Output Schema:
{{
  "execution_quality": "EXCELLENT" | "ACCEPTABLE" | "POOR",
  "outcome_diagnosis": "PROFIT_TARGET_HIT" | "STOPPED_OUT_VALID" | "STOPPED_OUT_PREMATURE" | "MARKET_REGIME_SHIFT",
  "lessons_learned": "Key takeaway from this trade",
  "confidence_adjustment": -0.1 to 0.1
}}
"""

"""
Trade Analysis Prompt Generator.
Builds structured prompts for LLM trade decision-making conforming to TradeDecisionSchema.
"""

import json
from typing import Any, Dict

from ai.models import TradeContext


SYSTEM_TRADE_ANALYSIS_INSTRUCTION = """You are an elite quantitative crypto scalp trader and risk manager.
Your task is to analyze market intelligence (Technical Analysis, Volume Profile, Liquidity Clusters, Macro Correlation, Session Context, and Past Trade Outcomes) and determine whether to execute a scalp trade.

MANDATORY RULES:
1. Capital Preservation First: High confidence (> 0.60) is required for any entry. If signals conflict or risk is unclear, output action "SKIP" or "WAIT".
2. Strict Risk Limits: Position size percentage must never exceed 1.0% of equity.
3. Logical Pricing Geometry:
   - For LONG: Stop Loss MUST be strictly below entry price. Take Profit 1 must be strictly above entry price.
   - For SHORT: Stop Loss MUST be strictly above entry price. Take Profit 1 must be strictly below entry price.
4. DCA Strategy:
   - If market is strongly trending or high volatility, choose "NONE" or max 1 step.
   - For mean-reversion setups, "BOUNDED_PULLBACK" may be used with max 2 steps.
5. You MUST return ONLY valid JSON matching the required schema without conversational fluff.
"""


def build_trade_analysis_prompt(context: TradeContext) -> str:
    """Format trade context into a structured prompt for the LLM."""
    data = context.to_prompt_dict()

    prompt = f"""{SYSTEM_TRADE_ANALYSIS_INSTRUCTION}

### CURRENT MARKET INTELLIGENCE:
{json.dumps(data, indent=2)}

### REQUIRED JSON OUTPUT STRUCTURE:
{{
  "action": "ENTER_LONG" | "ENTER_SHORT" | "SKIP" | "WAIT",
  "confidence": 0.0 to 1.0,
  "reasoning": "Concise step-by-step reasoning explaining why this trade is taken or skipped",
  "entry_price": float (recommended price),
  "stop_loss": float (invalidating price level),
  "take_profit_1": float (primary R:R target),
  "take_profit_2": float (extended runner target),
  "position_size_pct": float (strictly <= 1.0),
  "dca_strategy": "NONE" | "BOUNDED_PULLBACK" | "TREND_PYRAMID",
  "max_dca_steps": 0 | 1 | 2,
  "key_risks": ["Risk 1", "Risk 2"]
}}

Analyze the data now and provide the JSON decision:"""

    return prompt

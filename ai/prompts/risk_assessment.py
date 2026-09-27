"""
Risk Assessment Prompt Generator.
Builds prompts for portfolio exposure, correlation clustering, and risk limits.
"""

import json
from typing import Any, Dict


SYSTEM_RISK_INSTRUCTION = """You are a Chief Risk Officer for an institutional crypto trading desk.
Assess whether taking a new position poses excessive systemic risk given current market volatility and portfolio exposure.
Return ONLY valid JSON.
"""


def build_risk_assessment_prompt(portfolio_summary: Dict[str, Any], candidate_symbol: str) -> str:
    """Format portfolio and candidate symbol into risk assessment prompt."""
    return f"""{SYSTEM_RISK_INSTRUCTION}

Candidate Symbol: {candidate_symbol}
Current Portfolio Exposure:
{json.dumps(portfolio_summary, indent=2)}

JSON Output Schema:
{{
  "allow_trade": true | false,
  "risk_score": 0.0 to 1.0 (1.0 = extreme risk),
  "max_allowed_size_pct": float,
  "warnings": ["Warning 1", "Warning 2"]
}}
"""

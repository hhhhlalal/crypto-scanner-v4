"""Small process identity for optional cycle telemetry. No storage or research imports."""

import hashlib
import json
import os
from dataclasses import asdict
from functools import lru_cache


@lru_cache(maxsize=1)
def identity():
    from config import (
        EXCHANGE,
        LEARNING,
        PAPER_PORTFOLIO,
        PAPER_TRACKER,
        POLICY_GOVERNANCE,
        TRADE_LIFECYCLE,
    )

    values = [
        EXCHANGE.exchange_id,
        LEARNING.strategy_version,
        LEARNING.fee_bps_per_side,
        LEARNING.slippage_bps_per_side,
        LEARNING.funding_bps_per_8h,
        LEARNING.auto_promote,
        POLICY_GOVERNANCE.auto_run_daily,
        asdict(TRADE_LIFECYCLE),
        asdict(PAPER_PORTFOLIO),
        asdict(PAPER_TRACKER),
    ]
    raw = json.dumps(values, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return {
        "commit": os.environ.get("SCANNER_COMMIT_SHA", "").lower(),
        "configuration": hashlib.sha256(raw.encode()).hexdigest(),
    }

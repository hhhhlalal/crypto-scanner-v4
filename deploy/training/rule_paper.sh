#!/usr/bin/env bash
# ==============================================================================
# Daily forward paper trial for one fixed portfolio rule (default: 20-day
# time-series momentum on 20 USD-M perpetuals). Paper only: public market data,
# no API key, no order endpoint.
#
#   bash deploy/training/rule_paper.sh
#
# Run once a day shortly after 00:00 UTC (the daily bar close), e.g. cron:
#   10 0 * * * cd /opt/crypto-scanner && bash deploy/training/rule_paper.sh >> logs/rule_paper.log 2>&1
#
# Environment (all optional):
#   TRIAL_ID    fixed name for this trial (default tsmom20)
#   RULE        tsmom | xsmom | xsrev | carry (default tsmom)
#   PARAMS      space-separated name=value pairs (default "lookback=20")
#   SYMBOLS     comma-separated basket (default: the 20 used in research)
#   START       ISO start date, only read the first time a trial id is used
#   REPORT_DIR  where the daily report goes (default reports/paper)
# Changing RULE, PARAMS or SYMBOLS for an existing TRIAL_ID is refused: start a
# new TRIAL_ID instead, so a running trial is never quietly re-tuned.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$ROOT"
if [[ -n "${PYTHON_BIN:-}" ]]; then
    PYTHON="$PYTHON_BIN"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
    PYTHON="$ROOT/.venv/bin/python"
else
    PYTHON="python3"
fi

TRIAL_ID="${TRIAL_ID:-tsmom20}"
RULE="${RULE:-tsmom}"
PARAMS="${PARAMS:-lookback=20}"
SYMBOLS="${SYMBOLS:-BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT,DOGE/USDT,ADA/USDT,AVAX/USDT,LINK/USDT,LTC/USDT,DOT/USDT,TRX/USDT,BCH/USDT,SUI/USDT,NEAR/USDT,AAVE/USDT,UNI/USDT,FIL/USDT,ATOM/USDT,APT/USDT}"
REPORT_DIR="${REPORT_DIR:-reports/paper}"
mkdir -p "$REPORT_DIR"

PARAM_ARGS=()
for pair in $PARAMS; do PARAM_ARGS+=(--param "$pair"); done
START_ARGS=()
if [[ -n "${START:-}" ]]; then START_ARGS+=(--start "$START"); fi

# 80 days covers the 20-day lookback with room; inserts skip bars already stored.
SINCE="$("$PYTHON" -c 'import datetime as d; print((d.datetime.now(d.timezone.utc) - d.timedelta(days=80)).date())')"
echo "$(date -u +%FT%TZ) rule paper $TRIAL_ID: collecting since $SINCE"
"$PYTHON" learning_cli.py collect --symbols "$SYMBOLS" --timeframes 1h,1d --since "$SINCE"

"$PYTHON" learning_cli.py rule-paper step --trial-id "$TRIAL_ID" --rule "$RULE" --symbols "$SYMBOLS" \
    "${PARAM_ARGS[@]}" ${START_ARGS[@]+"${START_ARGS[@]}"}
"$PYTHON" learning_cli.py rule-paper report --trial-id "$TRIAL_ID" --rule "$RULE" --symbols "$SYMBOLS" \
    "${PARAM_ARGS[@]}" --json "$REPORT_DIR/$TRIAL_ID.json" --markdown "$REPORT_DIR/$TRIAL_ID.md" > /dev/null
echo "$(date -u +%FT%TZ) report: $REPORT_DIR/$TRIAL_ID.md"

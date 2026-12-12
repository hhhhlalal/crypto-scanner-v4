#!/usr/bin/env bash
# ==============================================================================
# research_cycle.sh — one command from market history to a go/no-go verdict.
#
# Paper research only: reads public market data, trains candidate models and
# writes reports. It never promotes a model, places an order or uses API keys.
#
# Settings (environment variables, all optional):
#   SINCE       history start date (default: 365 days ago)
#   TOP         number of top-liquidity USDT perpetuals to collect (default 15)
#   STRIDE      bootstrap stride in label bars (default 4)
#   REPORT_DIR  where reports go (default reports/research)
#   STRICT=1    exit with code 2 when the verdict is not GO (for cron alerts)
#   SKIP_COLLECT=1  reuse the bars already in the database
#   SOURCE=vision   download from data.binance.vision archives instead of the
#                   REST API (use when fapi.binance.com answers HTTP 451);
#                   needs SYMBOLS, since the archive has no liquidity ranking
#   SYMBOLS     fixed list, e.g. BTC/USDT,ETH/USDT (default for SOURCE=vision:
#               20 large USD-M perpetuals)
#   DERIVATIVES_FEATURES_ENABLED=true  with SOURCE=vision, also download the
#               5-minute open interest / long-short metrics and train with them
#               (research-only: such a model is never promoted)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$PROJECT_ROOT"

if [[ -n "${PYTHON_BIN:-}" ]]; then
    :
elif [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
    PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
else
    PYTHON_BIN="python3"
fi

SINCE="${SINCE:-$("$PYTHON_BIN" -c 'import datetime as d; print((d.date.today() - d.timedelta(days=365)).isoformat())')}"
TOP="${TOP:-15}"
STRIDE="${STRIDE:-4}"
REPORT_DIR="${REPORT_DIR:-reports/research}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_DIR="$REPORT_DIR/$STAMP"
mkdir -p "$RUN_DIR"

step() {
    local name="$1"
    shift
    echo ""
    echo ">>> $name: $PYTHON_BIN learning_cli.py $*"
    "$PYTHON_BIN" learning_cli.py "$@" > "$RUN_DIR/$name.json"
    echo "    saved $RUN_DIR/$name.json"
}

echo "Research cycle $STAMP (since $SINCE, top $TOP, stride $STRIDE)"
DEFAULT_SYMBOLS="BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT,DOGE/USDT,ADA/USDT,AVAX/USDT,LINK/USDT,LTC/USDT,DOT/USDT,TRX/USDT,BCH/USDT,SUI/USDT,NEAR/USDT,AAVE/USDT,UNI/USDT,FIL/USDT,ATOM/USDT,APT/USDT"
if [[ "${SKIP_COLLECT:-0}" != "1" ]]; then
    if [[ "${SOURCE:-rest}" == "vision" ]]; then
        VISION_ARGS=()
        if [[ "${DERIVATIVES_FEATURES_ENABLED:-false}" == "true" ]]; then
            VISION_ARGS+=(--metrics)
        fi
        step collect collect-vision --symbols "${SYMBOLS:-$DEFAULT_SYMBOLS}" --since "$SINCE" ${VISION_ARGS[@]+"${VISION_ARGS[@]}"}
    elif [[ -n "${SYMBOLS:-}" ]]; then
        step collect collect --symbols "$SYMBOLS" --since "$SINCE"
    else
        step collect collect --top-liquid "$TOP" --new-only --since "$SINCE"
    fi
fi
step bootstrap bootstrap --stride "$STRIDE"
step train train --candidate-only
step train-economic train-economic
step policy-lab policy-lab
step entry-policy-lab entry-policy-lab
step backtest backtest

REPORT_ARGS=(research-report --json "$RUN_DIR/verdict.json" --markdown "$RUN_DIR/verdict.md")
if [[ "${STRICT:-0}" == "1" ]]; then
    REPORT_ARGS+=(--fail-on-no-go)
fi
set +e
"$PYTHON_BIN" learning_cli.py "${REPORT_ARGS[@]}" > /dev/null
STATUS=$?
set -e
cp "$RUN_DIR/verdict.md" "$REPORT_DIR/LATEST.md"
echo ""
cat "$RUN_DIR/verdict.md"
echo "Full reports: $RUN_DIR"
exit "$STATUS"

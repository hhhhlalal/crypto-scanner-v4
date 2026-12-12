#!/usr/bin/env bash
# ==============================================================================
# run_pipeline.sh — Script điều phối quy trình Training từ A-Z
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# Ưu tiên sử dụng python từ virtualenv
if [[ -f "$PROJECT_ROOT/.venv/bin/python" ]]; then
    PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
else
    PYTHON_BIN="python3"
fi

cd "$PROJECT_ROOT"

echo "========================================================================"
echo "  CRYPTO SCANNER — CHU TRÌNH TRAINING TOÀN DIỆN"
echo "  Python: $PYTHON_BIN"
echo "  Root:   $PROJECT_ROOT"
echo "========================================================================"

show_menu() {
    echo ""
    echo "Chọn giai đoạn muốn thực hiện:"
    echo "  1) Chạy trọn chu trình nghiên cứu (Collect -> Bootstrap -> Train -> Labs -> Báo cáo đạt/không đạt)"
    echo "  2) Thu thập dữ liệu lịch sử nến (learning_cli.py collect)"
    echo "  3) Bootstrap chỉ báo kỹ thuật & nhãn (learning_cli.py bootstrap)"
    echo "  4) Tạo outcome OHLCV proxy (learning_cli.py outcome-factory)"
    echo "  5) Phân tích outcome các plan (learning_cli.py analyze-outcomes)"
    echo "  6) Huấn luyện Trend/Direction ML Model (learning_cli.py train)"
    echo "  7) Huấn luyện Economic / Macro Model (learning_cli.py train-economic)"
    echo "  8) Chạy Entry & Exit Policy Labs (learning_cli.py entry-policy-lab / policy-lab)"
    echo "  9) Đánh giá chế độ thị trường (learning_cli.py regime-evaluation)"
    echo " 10) Xem tổng quan trạng thái học (learning_cli.py overview)"
    echo "  0) Thoát"
    echo ""
}

run_step() {
    local title="$1"
    shift
    echo ""
    echo ">>> [BƯỚC] $title"
    echo ">>> Thực thi: $PYTHON_BIN $@"
    "$PYTHON_BIN" "$@"
}

if [[ $# -eq 0 ]]; then
    show_menu
    read -rp "Nhập lựa chọn của bạn [0-10]: " CHOICE
else
    CHOICE="$1"
fi

case "$CHOICE" in
    1)
        echo "🚀 Chạy trọn chu trình nghiên cứu: dữ liệu → huấn luyện → báo cáo đạt/không đạt..."
        bash "$SCRIPT_DIR/research_cycle.sh"
        ;;
    2)
        read -rp "Số lượng coin top liquid (mặc định 15): " TOP
        TOP=${TOP:-15}
        read -rp "Lấy dữ liệu từ ngày (YYYY-MM-DD, mặc định 365 ngày trước): " SINCE
        SINCE=${SINCE:-$("$PYTHON_BIN" -c 'import datetime as d; print((d.date.today() - d.timedelta(days=365)).isoformat())')}
        run_step "Thu thập dữ liệu" learning_cli.py collect --top-liquid "$TOP" --new-only --since "$SINCE"
        ;;
    3)
        read -rp "Stride (bước nhảy nến, mặc định 4): " STRIDE
        STRIDE=${STRIDE:-4}
        run_step "Bootstrap features" learning_cli.py bootstrap --stride "$STRIDE"
        ;;
    4)
        run_step "Sinh Outcome Proxy" learning_cli.py outcome-factory
        ;;
    5)
        run_step "Phân tích Outcome" learning_cli.py analyze-outcomes
        ;;
    6)
        echo "Đang train LightGBM/XGBoost Model..."
        run_step "Huấn luyện ML Model" learning_cli.py train
        ;;
    7)
        run_step "Huấn luyện Economic Model" learning_cli.py train-economic
        ;;
    8)
        run_step "Entry Policy Lab" learning_cli.py entry-policy-lab
        run_step "Exit Policy Lab" learning_cli.py policy-lab
        ;;
    9)
        run_step "Đánh giá Regime" learning_cli.py regime-evaluation
        ;;
    10)
        run_step "Xem Overview" learning_cli.py overview
        ;;
    0)
        echo "Tạm biệt."
        exit 0
        ;;
    *)
        echo "Lựa chọn không hợp lệ."
        exit 1
        ;;
esac

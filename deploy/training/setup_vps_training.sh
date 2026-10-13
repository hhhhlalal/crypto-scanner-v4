#!/usr/bin/env bash
# ==============================================================================
# setup_vps_training.sh — Cài đặt môi trường VPS để Training Crypto Scanner
# ==============================================================================
set -euo pipefail

echo "========================================================================"
echo "  CRYPTO SCANNER — VPS TRAINING ENVIRONMENT SETUP"
echo "========================================================================"

# 1. Kiểm tra quyền root / sudo
if [[ $EUID -ne 0 ]]; then
    echo "❌ Lỗi: Vui lòng chạy script với quyền sudo:"
    echo "   sudo bash deploy/training/setup_vps_training.sh"
    exit 1
fi

# 2. Kiểm tra hệ điều hành
if [[ $(uname -s) != "Linux" ]]; then
    echo "❌ Lỗi: Script này chỉ hỗ trợ hệ điều hành Linux (Ubuntu/Debian)."
    exit 1
fi

ARCH=$(uname -m)
echo "ℹ️  Kiến trúc CPU: $ARCH"
case "$ARCH" in
    x86_64|aarch64) ;;
    *) echo "❌ Cảnh báo: Kiến trúc $ARCH chưa được kiểm thử chính thức.";;
esac

# 3. Tự động kiểm tra và tạo SWAP (Rất quan trọng cho VPS khi train ML để tránh OOM Killer)
TOTAL_RAM_KB=$(grep MemTotal /proc/meminfo | awk '{print $2}')
TOTAL_RAM_MB=$((TOTAL_RAM_KB / 1024))
TOTAL_SWAP_KB=$(grep SwapTotal /proc/meminfo | awk '{print $2}')
TOTAL_SWAP_MB=$((TOTAL_SWAP_KB / 1024))

echo "ℹ️  RAM vật lý: ${TOTAL_RAM_MB} MB | Swap hiện tại: ${TOTAL_SWAP_MB} MB"

if [[ $TOTAL_SWAP_MB -lt 2048 && $TOTAL_RAM_MB -lt 6144 ]]; then
    echo "⚡ RAM khả dụng < 6GB và Swap < 2GB. Đang tự động cấu hình 4GB Swap file..."
    if [[ ! -f /swapfile_training ]]; then
        fallocate -l 4G /swapfile_training || dd if=/dev/zero of=/swapfile_training bs=1M count=4096
        chmod 600 /swapfile_training
        mkswap /swapfile_training
        swapon /swapfile_training
        if ! grep -q "/swapfile_training" /etc/fstab; then
            echo '/swapfile_training none swap sw 0 0' >> /etc/fstab
        fi
        echo "✅ Đã kích hoạt 4GB Swap file tại /swapfile_training."
    else
        echo "ℹ️  /swapfile_training đã tồn tại, kích hoạt lại..."
        swapon /swapfile_training || true
    fi
fi

# 4. Cài đặt các gói hệ thống cần thiết
echo "📦 Đang cập nhật APT và cài đặt các dependencies hệ thống..."
apt-get update -y
apt-get install -y \
    git \
    python3 \
    python3-venv \
    python3-pip \
    libgomp1 \
    tmux \
    htop \
    curl \
    ca-certificates \
    build-essential \
    ufw

echo "✅ Đã cài đặt xong gói hệ thống (đặc biệt libgomp1 cho OpenMP/LightGBM)."

# 5. Xác định thư mục dự án
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
CALLING_USER="${SUDO_USER:-$(whoami)}"

echo "ℹ️  Thư mục dự án: $PROJECT_ROOT"
echo "ℹ️  User thực thi: $CALLING_USER"

# 6. Tạo cấu trúc thư mục dữ liệu, model và log
echo "📁 Đang tạo cấu trúc thư mục làm việc..."
mkdir -p "$PROJECT_ROOT/data"
mkdir -p "$PROJECT_ROOT/models/candidates"
mkdir -p "$PROJECT_ROOT/logs"

# 7. Khởi tạo virtual environment cho Training
VENV_DIR="$PROJECT_ROOT/.venv"
echo "🐍 Đang khởi tạo virtualenv tại $VENV_DIR..."

if [[ ! -d "$VENV_DIR" ]]; then
    runuser -u "$CALLING_USER" -- python3 -m venv "$VENV_DIR"
fi

# Nâng cấp pip và cài đặt packages bằng chính user gọi lệnh (không chạy pip dưới quyền root)
echo "📥 Đang cài đặt thư viện Python từ requirements.txt..."
runuser -u "$CALLING_USER" -- "$VENV_DIR/bin/python" -m pip install --upgrade pip
runuser -u "$CALLING_USER" -- "$VENV_DIR/bin/python" -m pip install --no-cache-dir -r "$PROJECT_ROOT/requirements.txt"

# 8. Kiểm tra tính tương thích môi trường
echo "🔍 Đang chạy kiểm tra môi trường qua check_environment.py..."
runuser -u "$CALLING_USER" -- "$VENV_DIR/bin/python" "$PROJECT_ROOT/check_environment.py"

# 9. Chuẩn bị file cấu hình mẫu cho training nếu chưa có .env
if [[ ! -f "$PROJECT_ROOT/.env" ]]; then
    if [[ -f "$PROJECT_ROOT/deploy/training/training.env.example" ]]; then
        cp "$PROJECT_ROOT/deploy/training/training.env.example" "$PROJECT_ROOT/.env"
        chown "$CALLING_USER:$CALLING_USER" "$PROJECT_ROOT/.env"
        echo "📄 Đã tạo file .env từ template deploy/training/training.env.example."
    elif [[ -f "$PROJECT_ROOT/.env.example" ]]; then
        cp "$PROJECT_ROOT/.env.example" "$PROJECT_ROOT/.env"
        chown "$CALLING_USER:$CALLING_USER" "$PROJECT_ROOT/.env"
        echo "📄 Đã tạo file .env từ template .env.example."
    fi
fi

# 10. Phân quyền sở hữu toàn bộ thư mục cho user
chown -R "$CALLING_USER:$CALLING_USER" "$PROJECT_ROOT/data" "$PROJECT_ROOT/models" "$PROJECT_ROOT/logs"

echo "========================================================================"
echo "🎉 HOÀN TẤT THIẾT LẬP MÔI TRƯỜNG TRAINING TRÊN VPS!"
echo "========================================================================"
echo "Để bắt đầu sử dụng, hãy chuyển về user bình thường (không dùng root):"
echo ""
echo "1. Kích hoạt môi trường ảo:"
echo "   source .venv/bin/activate"
echo ""
echo "2. Chạy dashboard trực quan trên VPS (port 8766):"
echo "   python training_app.py --host 127.0.0.1 --port 8766 --no-browser"
echo ""
echo "3. Chạy pipeline training hoàn chỉnh:"
echo "   bash deploy/training/run_pipeline.sh"
echo ""
echo "4. Quản lý tác vụ training nền không lo đứt mạng SSH:"
echo "   tmux new -s training"
echo "   python learning_cli.py train"
echo "   (Nhấn Ctrl+B rồi D để detach; gõ 'tmux attach -t training' để vào lại)"
echo "========================================================================"

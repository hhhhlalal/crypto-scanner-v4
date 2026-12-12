# Hướng dẫn Thiết lập Môi trường VPS & Thực thi Training Hệ thống Crypto Scanner

Tài liệu này cung cấp hướng dẫn toàn diện để triển khai **môi trường VPS (Virtual Private Server) hoặc Container (Docker)** chuyên dụng cho việc thu thập dữ liệu lịch sử, xử lý đặc trưng kỹ thuật, nghiên cứu chính sách (Policy Lab) và huấn luyện mô hình Machine Learning (LightGBM, XGBoost, Economic Models) của hệ thống **Crypto Scanner v4**.

Đây là bản mẫu triển khai; chưa được nghiệm thu bằng Docker build hoặc trên VPS Linux.
Dùng checkout, database và thư mục model riêng cho nghiên cứu; không mount database/model
đang được scanner vận hành ghi. Dashboard có thao tác ghi và chưa có xác thực người dùng,
nên chỉ truy cập qua localhost và SSH tunnel.

---

## 1. Kiến trúc & Nguyên tắc cốt lõi

1. **Phân tách ranh giới (Separation of Concerns)**:
   - Môi trường **Training / Research** được tách biệt hoàn toàn khỏi tiến trình **Live/Paper Scanner**.
   - Quá trình training tiêu tốn nhiều CPU/RAM sẽ không làm ảnh hưởng đến độ trễ bắt tín hiệu (quote latency) của bot quét lệnh thời gian thực.
2. **Không cần API Key nhạy cảm**:
   - Quá trình train mô hình chỉ sử dụng dữ liệu thị trường công khai (public OHLCV/orderbook) và dữ liệu paper SQLite (`data/learning.db`). Bạn **không** cần cung cấp API Key có quyền giao dịch thực trên môi trường này.
3. **Hai phương án thực thi**:
   - **Cách 1: Containerized (Docker & Docker Compose)**: Nhanh chóng, độc lập, chạy trên mọi hệ điều hành/cloud provider.
   - **Cách 2: Native Linux VPS (Ubuntu 22.04 / 24.04 LTS)**: Tối ưu hiệu năng CPU tối đa, tích hợp Systemd service và Swap tự động.

---

## 2. Tiêu chí chọn VPS (Hardware Sizing)

Machine Learning với tập dữ liệu nến nhiều khung thời gian đòi hỏi tài nguyên tính toán cao hơn bot quét thông thường:

| Hạng mục | Cấu hình tối thiểu | Cấu hình khuyến nghị |
|---|---|---|
| **CPU** | 2 vCPU (x86_64 hoặc ARM64) | 4–8 vCPU |
| **RAM** | 4 GB (+ 4 GB Swap) | 8–16 GB |
| **Ổ cứng** | 30 GB SSD / NVMe | 50–100 GB NVMe |
| **Hệ điều hành** | Ubuntu 22.04 / 24.04 LTS | Ubuntu 24.04 LTS |
| **Nhà cung cấp** | Hetzner, Vultr, DigitalOcean, Oracle Cloud (Ampere A1) | Hetzner Cloud (CPX31 / CCX13) hoặc OVH |

> [!IMPORTANT]
> **Hiện tượng OOM-Killer trên VPS RAM thấp**: Nếu VPS chỉ có 2 GB – 4 GB RAM, quá trình training mô hình cây quyết định (LightGBM/XGBoost) rất dễ bị hệ điều hành Linux "bắn hạ" (Exit code 137 / Killed). Bộ script cài đặt tự động sẽ **tự cấu hình 4 GB Swap** để giải quyết triệt để vấn đề này.

---

## 3. Cách 1: Triển khai nhanh bằng Docker & Docker Compose

Nếu VPS của bạn đã cài đặt Docker và Docker Compose:

### Bước 1: Tải mã nguồn về VPS
```bash
git clone https://github.com/hhhhlalal/crypto-scanner-v4.git
cd crypto-scanner-v4
```

### Bước 2: Khởi động Web Console / Dashboard nền
```bash
# Tạo volume trong checkout nghiên cứu riêng trước khi Docker khởi chạy.
mkdir -p data models/candidates logs
# Image chạy UID/GID 1000; các thư mục này cần cho phép UID 1000 ghi.
sudo chown -R 1000:1000 data models logs
# Build image và khởi chạy Dashboard ở chế độ nền (port 8766)
docker compose -f deploy/docker/docker-compose.training.yml up -d training-dashboard
```

Kiểm tra trạng thái container:
```bash
docker compose -f deploy/docker/docker-compose.training.yml ps
docker compose -f deploy/docker/docker-compose.training.yml logs -f training-dashboard
```

### Bước 3: Chạy các lệnh Training qua Docker Runner
Dữ liệu (`data/`), model (`models/`) và log (`logs/`) được mount trực tiếp ra thư mục máy chủ VPS:
```bash
# Xem tổng quan trạng thái học:
docker compose -f deploy/docker/docker-compose.training.yml run --rm training-runner python learning_cli.py overview

# Thu thập dữ liệu nến:
docker compose -f deploy/docker/docker-compose.training.yml run --rm training-runner python learning_cli.py collect --top-liquid 15 --new-only

# Huấn luyện mô hình Trend Predictor:
docker compose -f deploy/docker/docker-compose.training.yml run --rm training-runner python learning_cli.py train
```

---

## 4. Cách 2: Triển khai trực tiếp (Native VPS) với 1-Click Script

Đây là phương pháp tối ưu hóa hiệu năng tốt nhất cho Linux (Ubuntu / Debian).

### Bước 1: Chuẩn bị VPS & Clone Repo
Đăng nhập SSH vào VPS:
```bash
ssh ubuntu@YOUR_VPS_IP
```

Clone mã nguồn:
```bash
git clone https://github.com/hhhhlalal/crypto-scanner-v4.git
cd crypto-scanner-v4
```

### Bước 2: Chạy script cài đặt tự động
```bash
sudo bash deploy/training/setup_vps_training.sh
```

**Script sẽ tự động thực hiện:**
1. Kiểm tra kiến trúc CPU (x86_64 / ARM64).
2. Tự động tạo và kích hoạt **4 GB Swap File** chống tràn bộ nhớ (OOM).
3. Cài đặt các thư viện hệ điều hành cốt lõi: `libgomp1` (OpenMP cho LightGBM), `build-essential`, `python3-venv`, `tmux`, `htop`.
4. Tạo môi trường ảo `.venv/`, cài các ràng buộc dependency từ [requirements.txt](../requirements.txt).
5. Chạy [check_environment.py](../check_environment.py) để kiểm tra môi trường; kết quả này không thay thế kiểm thử hay nghiệm thu vận hành.
6. Khởi tạo cấu trúc thư mục dữ liệu `data/`, `models/candidates`, `logs/`.

---

## 5. Quản lý tiến trình Training dài hạn với Tmux

Quá trình thu thập nến lịch sử và huấn luyện mô hình có thể kéo dài từ 30 phút đến vài giờ. Để không bị gián đoạn khi bạn tắt máy tính hoặc mất kết nối SSH, hãy dùng `tmux`:

```bash
# 1. Tạo session tmux mới
tmux new -s training

# 2. Kích hoạt môi trường ảo
source .venv/bin/activate

# 3. Chạy pipeline training hoặc lệnh bất kỳ
bash deploy/training/run_pipeline.sh
# hoặc: python learning_cli.py train

# 4. Thoát khỏi màn hình tmux mà lệnh vẫn chạy nền:
# Nhấn tổ hợp phím: Ctrl + B, sau đó nhấn phím D (Detach)

# 5. Đóng SSH / tắt laptop thoải mái.

# 6. Khi muốn vào lại xem tiến độ:
tmux attach -t training
```

### Chu trình nghiên cứu tự động và báo cáo đạt/không đạt

Một lệnh chạy hết: tải dữ liệu → tạo mẫu và nhãn → huấn luyện candidate → các lab → báo cáo.
Lệnh này không thăng hạng model, không đặt lệnh và không dùng API key.

```bash
SINCE=2025-01-01 TOP=20 bash deploy/training/research_cycle.sh
cat reports/research/LATEST.md
```

Nếu máy chủ đặt ở vùng bị Binance chặn (fapi.binance.com trả mã 451, ví dụ máy chủ ở Mỹ),
lấy dữ liệu từ kho công khai data.binance.vision thay cho API:

```bash
SOURCE=vision SINCE=2025-01-01 bash deploy/training/research_cycle.sh
# hoặc chỉ tải dữ liệu:
python learning_cli.py collect-vision --symbols BTC/USDT,ETH/USDT --since 2025-01-01
```

Kho này còn có open interest và tỷ lệ long/short 5 phút. Để thử chúng như feature cho model hướng:

```bash
python learning_cli.py collect-vision --symbols BTC/USDT,ETH/USDT --since 2025-01-01 --timeframes '' --no-funding --metrics
DERIVATIVES_FEATURES_ENABLED=true python learning_cli.py train --candidate-only
# hoặc cả vòng:
SOURCE=vision DERIVATIVES_FEATURES_ENABLED=true bash deploy/training/research_cycle.sh
```

Feature được ghép theo thời điểm: một bản ghi metrics đóng dấu T chỉ dùng khi T + 5 phút <= thời điểm tín hiệu,
funding chỉ dùng khi đã chốt. Đây là thử nghiệm nghiên cứu: scanner live chưa lưu lịch sử OI, nên model dùng
các feature này không bao giờ được thăng hạng (`derivatives_features_research_only`).

Ngoài model đoán hướng, có thể kiểm tra ngoài mẫu vài quy tắc danh mục đơn giản trên cùng giỏ coin
(momentum theo chuỗi thời gian, momentum chéo, đảo chiều chéo, funding carry, so với giữ đều):

```bash
python learning_cli.py rule-research --symbols BTC/USDT,ETH/USDT,SOL/USDT --timeframe 1d --split 2026-01-01 \
    --markdown reports/research/rules.md
```

Tham số của mỗi quy tắc chỉ được chọn trên giai đoạn trước `--split`; con số được tính là giai đoạn sau, sau phí,
trượt giá và funding thật. `GO` cần Sharpe ngoài mẫu từ 0,5, cận dưới bootstrap của lợi nhuận trung bình trên 0
và ít nhất 120 nến ngoài mẫu.

### Chạy thử paper trading cho một quy tắc

Một quy tắc có kết quả backtest tốt vẫn phải chạy tới trước trên dữ liệu chưa từng thấy. `rule_paper.sh` mỗi ngày
tải nến mới, ghi tỷ trọng mục tiêu của quy tắc cùng giá khớp giả (giá đóng nến 1h mới nhất), rồi tính lãi lỗ
từ lần khớp này tới lần sau, sau phí, trượt giá và funding thật. Không đặt lệnh, không cần API key.

```bash
bash deploy/training/rule_paper.sh            # chạy một lần, xem reports/paper/tsmom20.md
crontab -e                                    # chạy mỗi ngày lúc 00:10 UTC:
10 0 * * * cd /đường/dẫn/tới/repo && bash deploy/training/rule_paper.sh >> logs/rule_paper.log 2>&1
```

Quy tắc, tham số và giỏ coin bị khóa theo `TRIAL_ID`; muốn đổi thì đặt `TRIAL_ID` mới. Ngày bị lỡ (máy tắt)
được bỏ qua chứ không ghi bù. Cần ít nhất 90 ngày đã chốt funding mới nên kết luận.

Kết quả là một trong ba verdict, chỉ dựa trên dữ liệu ngoài mẫu sau phí, trượt giá và funding:

- `GO`: mọi cổng đều đạt (lợi nhuận kỳ vọng holdout > 0, cận dưới bootstrap > 0, walk-forward gộp > 0,
  ít nhất 2/3 fold có lãi, AUC đạt, drawdown trong giới hạn). Bước tiếp theo là paper trading, chưa phải tiền thật.
- `NO_GO`: không có lợi thế đáng tin sau chi phí. Không nên giao dịch model này.
- `INSUFFICIENT_DATA`: quá ít lệnh ngoài mẫu để kết luận. Cần thêm lịch sử.

Chạy định kỳ bằng cron (ví dụ 01:30 UTC mỗi Chủ nhật), `STRICT=1` trả mã 2 khi không phải `GO`:

```cron
30 1 * * 0 cd /opt/crypto-scanner-v4 && STRICT=1 bash deploy/training/research_cycle.sh >> logs/research_cycle.log 2>&1
```

---

## 6. Truy cập Giao diện Web Dashboard (ML & Wave Tracker)

Dashboard trực quan (`training_app.py`) cung cấp giao diện trực quan hóa đường cong hiệu chuẩn (Calibration curve), độ quan trọng đặc trưng (Feature importance), các vòng đời lệnh paper và forward trials.

### Khởi chạy thủ công:
```bash
source .venv/bin/activate
python training_app.py --host 127.0.0.1 --port 8766 --no-browser
```

### Hoặc cài đặt chạy 24/7 như dịch vụ Systemd:
```bash
sudo cp deploy/training/crypto-training-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crypto-training-dashboard
sudo systemctl status crypto-training-dashboard
```

### Bảo mật truy cập Dashboard:
Để bảo vệ an toàn cho dữ liệu nghiên cứu, có 2 cách truy cập:

#### Cách A: Dùng SSH Tunnel (Khuyến nghị cao nhất - Không cần mở port ra ngoài Internet)
Trên máy tính cá nhân của bạn (PowerShell hoặc Terminal), chạy lệnh:
```bash
ssh -L 8766:localhost:8766 ubuntu@YOUR_VPS_IP
```
Sau đó mở trình duyệt máy bạn vào:
- **ML Training Dashboard**: `http://127.0.0.1:8766/ml`
- **Wave Tracker Console**: `http://127.0.0.1:8766/`

Giữ port 8766 đóng với Internet; không mở UFW cho port này. Docker Compose đã
publish port trên `127.0.0.1` của VPS, nên dùng cùng SSH tunnel ở trên.

---

## 7. Chu trình Training hoàn chỉnh từ A đến Z

Bạn có thể chạy menu tương tác qua lệnh:
```bash
bash deploy/training/run_pipeline.sh
```

Hoặc thực hiện từng bước tuần tự:

```mermaid
flowchart TD
    A[1. Thu thập dữ liệu: collect] --> B[2. Bootstrap Features: bootstrap]
    B --> C[3. Outcome Factory / Replay Plans]
    C --> D[4. Phân tích kết quả: analyze-outcomes]
    D --> E[5. Huấn luyện Model: train]
    E --> F[6. Huấn luyện Economic Model: train-economic]
    F --> G[7. Policy Labs: entry/exit-policy-lab]
    G --> H[8. Đánh giá Regime & Overview]
```

### Chi tiết các câu lệnh:

```bash
# Bước 1: Thu thập dữ liệu nến top thanh khoản
python learning_cli.py collect --top-liquid 15 --new-only

# Bước 2: Tính toán chỉ báo kỹ thuật và đặc trưng
python learning_cli.py bootstrap --stride 4

# Bước 3: Tạo outcome dữ liệu proxy
python learning_cli.py outcome-factory

# Bước 4: Phân tích kết quả các plan
python learning_cli.py analyze-outcomes

# Bước 5: Huấn luyện mô hình Walk-forward LightGBM / XGBoost
python learning_cli.py train

# Bước 6: Huấn luyện mô hình xác suất khớp và kỳ vọng lợi nhuận
python learning_cli.py train-economic

# Bước 7: Thử nghiệm chính sách điểm vào/ra lệnh
python learning_cli.py entry-policy-lab
python learning_cli.py exit-policy-lab

# Bước 8: Đánh giá phân loại chế độ thị trường (Trend / Choppy / Volatility)
python learning_cli.py regime-evaluation

# Bước 9: Kiểm tra tổng quan toàn bộ hệ thống học
python learning_cli.py overview
```

---

## 8. Đồng bộ Model sang Môi trường Live / Paper Scanner

Sau khi quá trình training hoàn tất và các model vượt qua các vòng kiểm định (Gates), các file model thành phẩm sẽ nằm trong thư mục `models/`:
- `models/lgbm_trend_predictor.txt`: Model phân loại xu hướng giá.
- `models/economic_fill_shadow.txt`: Model dự đoán xác suất khớp lệnh.
- `models/economic_profit_shadow.txt`: Model ước tính tỷ lệ lợi nhuận kinh tế.

### Chuyển model sang máy chủ Scanner:
```bash
# Dùng rsync hoặc scp từ máy training sang máy scanner:
scp models/*.txt ubuntu@SCANNER_VPS_IP:/var/lib/crypto-scanner/models/
```

Khởi động lại hoặc gửi tín hiệu reload cho tiến trình Scanner để áp dụng mô hình mới an toàn.

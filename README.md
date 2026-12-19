# Crypto Scanner v4

Scanner quét các cặp USDT Futures, tìm điểm vào LONG/SHORT và theo dõi kết quả trên tài khoản mô phỏng. Mỗi vị thế có một lần vào lệnh. Các báo cáo WAVE so sánh điểm vào, dừng lỗ và chốt lời trên cùng tập tín hiệu.

[Hướng dẫn sử dụng](docs/README.md) · [Bản đồ mã nguồn](docs/ARCHITECTURE.md) · [Dữ liệu lưu ở đâu](docs/DATA_LAYOUT.md) · [Bảng đổi import](docs/IMPORTS.md) · [Lịch sử phiên bản](docs/changelog/README.md)

## Chạy lần đầu trên Windows

Mở PowerShell tại thư mục chứa `main.py`. Các lệnh sau dùng Python 3.12 và giữ nguyên tệp `.env` nếu bạn đã có cấu hình.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python check_environment.py
python main.py --version
```

Để kiểm tra một vòng với dữ liệu thị trường công khai, chạy `python main.py --once`. Để quét liên tục và xem kết quả, mở hai cửa sổ PowerShell tại thư mục dự án.

| Cửa sổ | Lệnh | Kết quả |
| --- | --- | --- |
| 1 | `.\.venv\Scripts\python.exe main.py` | Scanner cập nhật dữ liệu và trạng thái lệnh mô phỏng |
| 2 | `.\.venv\Scripts\python.exe training_app.py` | Mở [bảng điều khiển](http://127.0.0.1:8766/ml) |

Nhấn `Ctrl+C` trong từng cửa sổ để dừng. Nếu dùng trình quản lý dịch vụ, xem [Windows](docs/WINDOWS_SETUP.md) hoặc [Ubuntu](docs/LINUX_DEPLOYMENT.md) và chỉ chạy một scanner trên cùng cơ sở dữ liệu.

## Lệnh thường dùng

Chạy các lệnh sau trong môi trường `.venv` đã kích hoạt. Hai lệnh WAVE bên dưới dùng đường dẫn SQLite mặc định. Nếu bạn đã đổi nơi lưu, hãy dùng đường dẫn của bạn.

| Việc cần làm | Lệnh |
| --- | --- |
| Xem trạng thái các thành phần | `python learning_cli.py overview` |
| Xem lệnh chờ và vị thế đang mở | `python learning_cli.py paper-board --watch` |
| Xem số dư, vốn và PnL | `python learning_cli.py paper-account` |
| Kiểm tra nhật ký huấn luyện | `python learning_cli.py training-jobs` |
| So sánh các phương án WAVE | `python -m learning.wave_lab data/learning.db --walk` |
| Đánh giá điểm vào, SL và TP | `python -m learning.trade_optimizer data/learning.db --detail` |
| Xem R:R thực tế và chỗ R bị mất | `python learning_cli.py rr-audit` |
| So sánh vùng vào và cách chốt lời trên cùng cơ hội | `python learning_cli.py rr-guard-replay` |
| Vùng WAVE quá hẹp hoặc SCALP không được cấp vốn? | [Kiểm tra và cấu hình Alpha.36](docs/ALPHA_36.md) |
| Vì sao ít lệnh và payoff thay đổi? | [So hai giai đoạn, thử entry và TP Alpha.35](docs/ALPHA_35.md) |
| Đối soát dòng tiền và khóa mẫu WAVE | [Hướng dẫn Alpha.34](docs/ALPHA_34.md) |
| Xếp hạng coin, chiều lệnh, điều kiện thị trường | `python learning_cli.py target-focus --summary` |
| Tra cứu toàn bộ lệnh | `python learning_cli.py --help` |

Lệnh mới chỉ nhận khi R:R ròng sau phí tại giá khớp xấu nhất đạt `MIN_NET_RR` (mặc định 1.2) và chốt toàn bộ tại TP; xem [R:R ròng tối thiểu](docs/RR_GUARD.md) nếu `.env` của bạn được chép từ bản cũ. Các báo cáo cần dữ liệu đã thu thập. Xem [cách đọc kết quả WAVE](docs/WAVE_OPTIMIZER.md) khi báo cáo thiếu mẫu hoặc thiếu dữ liệu tại thời điểm ra quyết định. Kết quả mô phỏng chưa chứng minh khả năng sinh lời khi giao dịch thật.

## Tìm mã nguồn

| Bạn muốn sửa | Xem trước |
| --- | --- |
| Nguồn giá, nến và funding | [data_collector](data_collector/) |
| Chỉ báo, thanh khoản, dòng tiền và tương quan | [market](market/) |
| Chu kỳ quét, chấm điểm và lập kế hoạch | [scanner](scanner/) · [scoring](scoring/) |
| Khớp lệnh, rủi ro và quản lý vốn mô phỏng | [tracking](learning/tracking/) · [execution](learning/execution/) · [portfolio](learning/portfolio/) |
| Học máy và thử nghiệm WAVE | [training](learning/training/) · [wave](learning/wave/) |
| CLI, giao diện và thông báo | [cli](learning/cli/) · [agent_web](agent_web/) · [app_dashboard](app_dashboard/) · [notifier](notifier/) |

**Khi nâng cấp** hãy giữ lại `.env`, cơ sở dữ liệu và bản mã nguồn đã dùng cho thí nghiệm đang chạy. Một số phiên kiểm định khóa mã nguồn và sẽ từ chối nối tiếp khi mã băm thay đổi. Xem [cách xử lý phiên đang chạy](docs/ARCHITECTURE.md#khi-nâng-cấp).

## Kiểm thử

```powershell
python -m pip install pytest
python -m pytest tests -q
node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js tests/test_research_ui.js
```

Các bài kiểm thử giao diện dùng Node.js. Pytest dùng cơ sở dữ liệu và thư mục log tạm, không chạm vào `data/learning.db` thật. Tệp `.env`, dữ liệu, nhật ký và mô hình huấn luyện cục bộ nằm ngoài Git; xem [nơi lưu dữ liệu](docs/DATA_LAYOUT.md).

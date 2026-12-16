# Bản đồ mã nguồn

[Mục lục tài liệu](README.md) · [Cách chạy](../README.md) · [Bảng đổi import](IMPORTS.md)

Các tệp khởi động ở thư mục gốc giữ nguyên tên để lệnh PowerShell, dịch vụ và tác vụ định kỳ tiếp tục hoạt động. Phần triển khai nằm cạnh các mô-đun cùng chức năng. Khi cần sửa một hành vi, bắt đầu từ luồng dưới đây rồi tìm tệp trong bảng.

## Một tín hiệu đi qua đâu?

```mermaid
flowchart TD
    A["Dữ liệu công khai"] --> B["data_collector"]
    B --> C["market"]
    C --> D["scoring"]
    D --> E["scanner"]
    E --> F["notifier"]
    E --> G["learning.pipeline"]
    G --> H["SQLite"]
    H --> I["Theo dõi lệnh mô phỏng"]
    I --> J["Danh mục mô phỏng"]
    J --> K["Bảng điều khiển"]
    H --> L["Nghiên cứu WAVE ngoại tuyến"]
    L --> M["Báo cáo so sánh"]
```

Sơ đồ mô tả đường đi của dữ liệu. [ScannerCore](../scanner/core.py) điều phối việc lấy dữ liệu và chấm điểm. [LearningStore](../learning/store.py) quản lý truy cập SQLite. Báo cáo WAVE được tạo riêng để đối chiếu các phương án trên cùng tín hiệu.

## Chọn nơi sửa

| Việc cần sửa | Bắt đầu ở | Phần triển khai |
| --- | --- | --- |
| Chu kỳ quét, sức khỏe và chế độ scalp | [main.py](../main.py) | [scanner](../scanner/) |
| Nến, funding, danh sách coin và quy tắc sàn | [DataCollector](../data_collector/__init__.py) | [data_collector](../data_collector/) |
| Phân tích kỹ thuật, sổ lệnh và tương quan | [Chỉ báo](../market/technical.py) | [market](../market/) |
| Điểm số, kế hoạch vào lệnh và TP/SL ban đầu | [Điều phối điểm số](../scoring/orchestrator.py) | [Lập kế hoạch](../scoring/trade_planner.py) |
| Cấu hình và biến môi trường | [.env.example](../.env.example) | [config](../config/) |
| Nội dung thông báo và gửi qua HTTP | [notifier](../notifier/) | [Định dạng](../notifier/formatters.py) · [Gửi](../notifier/transport.py) |
| CLI và báo cáo trạng thái | [learning_cli.py](../learning_cli.py) | [Tham số](../learning/cli/arguments.py) · [Xử lý lệnh](../learning/cli/) |
| Bảng điều khiển và ứng dụng web | [training_app.py](../training_app.py) · [agent_web_app.py](../agent_web_app.py) | [agent_web](../agent_web/) · [app_dashboard](../app_dashboard/) |
| Worker, vòng đời dịch vụ và cài đặt | [ops](../ops/) | [deploy](../deploy/) |
| Công cụ chẩn đoán chạy tay | [scripts](../scripts/) | [Bảng lệnh](IMPORTS.md#script-công-cụ) |

## Bên trong learning

| Nhóm | Trách nhiệm |
| --- | --- |
| [sources](../learning/sources/) · [capture](../learning/capture/) | Nguồn dữ liệu, lưu trữ bản chụp, định danh và phát lại phiên thị trường |
| [storage](../learning/storage/) | Schema, nến, dữ liệu huấn luyện, con trỏ đọc và lịch sử tác vụ |
| [features](../learning/features/) | Đặc trưng có sẵn tại thời điểm ra quyết định |
| [tracking](../learning/tracking/) | Đăng ký tín hiệu, điều kiện khớp và vòng đời lệnh qua [PaperTradeTracker](../learning/paper_trade_tracker.py) |
| [execution](../learning/execution/) | Mô phỏng khớp lệnh, kiểm tra báo giá, thoát từng phần và chi phí |
| [portfolio](../learning/portfolio/) | Tính khối lượng, giới hạn rủi ro, sổ cái, phí và thanh toán qua [PaperPortfolio](../learning/paper_portfolio.py) |
| [training](../learning/training/) · [economics](../learning/economics/) | Tạo nhãn, huấn luyện, ước tính xác suất khớp và hiệu quả sau chi phí |
| [evaluation](../learning/evaluation/) · [governance](../learning/governance/) | Đánh giá ngoài mẫu, theo dõi hiệu quả, quản lý phiên bản mô hình và chính sách |
| [research](../learning/research/) · [labs](../learning/labs/) | Thí nghiệm ngoại tuyến, báo cáo và quản lý vòng đời nghiên cứu |
| [wave](../learning/wave/) · [wave/optimizer](../learning/wave/optimizer/) | Phát lại và so sánh điểm vào, dừng lỗ, chốt lời, điều kiện tạm dừng |
| [cli](../learning/cli/) | Khai báo tham số, điều phối các nhóm lệnh và định dạng JSON |

Một số tệp vẫn nằm trực tiếp trong `learning/` vì hai lý do. [backtest](../learning/backtest.py), [economic_learning](../learning/economic_learning.py), [feature_schema](../learning/feature_schema.py), [forward_trial](../learning/forward_trial.py), [learning_efficacy](../learning/learning_efficacy.py), [regime](../learning/regime.py), [risk_engine](../learning/risk_engine.py), [scalp_replay](../learning/scalp_replay.py) và [trainer](../learning/trainer.py) có đường dẫn nằm trong mã băm phiên. [store](../learning/store.py), [paper_portfolio](../learning/paper_portfolio.py), [paper_trade_tracker](../learning/paper_trade_tracker.py), [pipeline](../learning/pipeline.py), [wave_lab](../learning/wave_lab.py) và [trade_optimizer](../learning/trade_optimizer.py) là điểm vào hoặc lệnh đã ghi trong tài liệu. Các tệp rời khác chỉ còn để chuyển hướng tên cũ, xem [bảng đổi import](IMPORTS.md#mô-đun-rời-trong-learning).

[Dữ liệu lưu ở đâu](DATA_LAYOUT.md) mô tả thư mục dữ liệu, log, mô hình và các bảng SQLite.

## Khi nâng cấp

Các lệnh `python main.py`, `python training_app.py`, `python learning_cli.py` và `python -m learning.trade_optimizer` giữ nguyên. Không cần đổi tên cơ sở dữ liệu hay biến môi trường cho lần sắp xếp này. Nếu script riêng nhập trực tiếp mô-đun nội bộ, tra [bảng đổi import](IMPORTS.md).

[Danh sách tệp dùng để đối chiếu phiên bản](../learning/sources/code.py) chứa đường dẫn tính từ thư mục gốc. Khi chuyển mô-đun và đổi import, nội dung tệp thay đổi nên mã băm có thể khác. Một phiên đã khóa phiên bản có thể từ chối nối tiếp với mã mới.

- Muốn hoàn tất phiên cũ, tiếp tục bằng đúng commit và môi trường đã tạo phiên đó.
- Muốn so sánh bản mới, lưu kết quả cũ rồi tạo phiên riêng. Giữ nguyên mã băm và bằng chứng của phiên trước.
- Nếu thiếu tệp nguồn, khôi phục bản mã đầy đủ trước khi chạy lại. Việc xác minh sẽ báo lỗi khi thiếu tệp.

## Khi thêm chức năng

1. Đặt mã vào nhóm phụ trách hành vi đó. Giữ phần đọc tham số và hiển thị tách khỏi tính toán.
2. Với lệnh mới, khai báo cờ trong [arguments.py](../learning/cli/arguments.py) và gọi hàm xử lý từ [learning_cli.py](../learning_cli.py). Tránh chạy tác vụ nặng ngay khi import.
3. Nếu thay đổi dữ liệu dùng để đối chiếu phiên bản, kiểm tra cả danh sách tệp và thứ tự băm. Đặt kiểm thử trong [tests](../tests/) và dùng cơ sở dữ liệu tạm.
4. Chạy `python -m pytest tests/test_project_layout.py -q` để kiểm tra import và đường dẫn. Các lệnh kiểm thử đầy đủ nằm trong [README](../README.md#kiểm-thử).

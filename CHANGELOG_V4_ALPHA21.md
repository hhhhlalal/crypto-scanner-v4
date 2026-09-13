# Alpha.21 — Phase 1: sửa tồn đọng

Phiên bản hiện tại: `4.0.0-alpha.21.1-version-sync`.
Đợt này hoàn tất **mục 1.1 — đồng bộ version**. Mục 1.2 (confluence theo nhóm)
và 1.3 (scanner health-check / heartbeat) sẽ được triển khai bằng các PR riêng,
sau khi người vận hành xác nhận đợt này. Đây là changelog chung duy nhất của
Phase 1; các PR sau cập nhật tiếp file này.

## 1. Thay đổi ở mục 1.1

- `VERSION.txt` chỉ chứa chuỗi phiên bản và một ký tự xuống dòng cuối file.
  Bỏ nhãn Alpha.17 đã cũ và chuyển hướng dẫn kiểm tra phiên bản sang README.
- `app_version.py` đọc `APP_VERSION` từ `VERSION.txt` cạnh chính module,
  không phụ thuộc thư mục đang đứng khi gọi CLI. Không còn literal version
  thứ hai phải sửa thủ công mỗi lần bump release.
- File version trống, có nhãn sản phẩm hoặc nội dung nhiều dòng bị từ chối
  rõ ràng; file thiếu không được thay bằng một version dự phòng đã cũ.
  Khi đóng gói/copy source phải giữ `VERSION.txt` cạnh `app_version.py`.
- `learning_cli.py --version` in chuỗi thuần, không còn tiền tố
  `Crypto Scanner `, để output khớp `VERSION.txt`. Đây là thay đổi format
  của riêng cờ này; các lệnh CLI khác giữ nguyên giao diện.
- Mọi nơi đang import `APP_VERSION` tiếp tục dùng cùng tên và nhận version
  mới khi khởi động lại ứng dụng. Các tiến trình đang chạy giữ version đã import.

## 2. Không thay đổi trong đợt này

PAPER/READ-ONLY. Không gửi lệnh thật. Không đổi công thức signal/score,
`confluence_ratio`, ngưỡng `CONSENSUS`, entry policy, exit policy hoặc phân bổ vốn.
Không đổi strategy/policy/target version của dữ liệu nghiên cứu hay model.
Không thay đổi point-in-time query, purge gap, điều kiện mở holdout một lần,
schema SQLite hoặc kết quả nghiên cứu đã lưu.

Phase 2 và Phase 3 chưa được triển khai. Phase 3 chỉ bắt đầu sau khi Phase 1
và Phase 2 đã merge và toàn bộ kiểm thử xanh.

## 3. Kiểm định

- Test đối chiếu output CLI với `VERSION.txt` và `APP_VERSION`, gọi CLI từ
  thư mục khác và xác nhận lệnh version không tạo DB.
- Test đổi riêng `VERSION.txt` làm module trả version mới, không sửa Python.
- Test từ chối file version trống hoặc còn chứa nhãn/hướng dẫn kiểu cũ.
- Thêm `pytest.ini` để `pytest tests/` tìm được các module root khi gọi bằng
  console script. CI cài pytest ở bước kiểm thử và chạy toàn bộ test qua pytest,
  bao gồm các test `unittest` hiện có; không thêm dependency vào scanner runtime.
- Kiểm thử cục bộ: `pytest tests/` có **393 test pass**, không skip;
  7 test JavaScript pass. `py_compile` sạch trên cả 99 file Python và
  `git diff --check` sạch.

```powershell
python learning_cli.py --version
Get-Content VERSION.txt
```

Trên Linux/macOS dùng `cat VERSION.txt`. Hai kết quả phải cùng là
`4.0.0-alpha.21.1-version-sync`.

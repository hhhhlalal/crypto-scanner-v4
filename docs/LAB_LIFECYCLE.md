# Vòng đời lab nghiên cứu — policy v1

Mục tiêu: có điểm kết thúc cho một giả thuyết, không tích lũy lab vô thời hạn.
Không archive module nào trong bản này. Nhãn chỉ phục vụ review, không tự tắt
scheduler, sửa signal/score, promote policy/model hoặc mở lại holdout.

## Hai loại trạng thái

Report giữ nguyên `status` cũ (`insufficient_data`, `candidate_rejected`,
`measured`...). Trường mới là `lifecycle.status`: `active`, `rejected`, `retired`.
Đây là phần bổ sung tương thích; đổi `status` gốc sẽ phá CLI/dashboard hiện có.

- **active**: giả thuyết còn được theo dõi; không có nghĩa đã có alpha hay đủ mẫu.
- **rejected**: giả thuyết có đủ bằng chứng bất lợi theo protocol đã đăng ký trước.
- **retired**: ngừng duy trì theo quyết định vận hành; không khẳng định giả thuyết sai.

Lab/candidate/status bị rejected trong một report không tự bác bỏ cả lab.
Không có dữ liệu, CI cắt qua 0, stale feed hoặc lỗi hạ tầng không phải bằng chứng
hiệu quả âm. Các lỗi đó phải được xử lý riêng.

## Tiêu chí khách quan trước khi review rejected

Policy v1 yêu cầu **3 chu kỳ kiểm định liên tiếp** với cả ba điều kiện:

1. Mỗi chu kỳ đã đủ gate mẫu/coverage/PIT/cost/regime được đóng băng trước khi
   xem kết quả; so sánh cùng utility sau chi phí và cùng baseline.
2. **Cận trên** CI 95% của cải thiện so với baseline < 0 ở từng chu kỳ.
   Cận dưới âm không đủ kết luận. Cần điều chỉnh multiple comparisons theo
   protocol; không lặp bootstrap/đổi seed tới khi có kết quả mong muốn.
3. Ba tập holdout khác nhau, không giao nhau (kể cả label horizon + purge), không
   phải chạy lại cùng dữ liệu, không dùng lại holdout đã mở để chọn candidate.
   Không tự coi non-overlap là độc lập thống kê: review phải xét phụ thuộc theo
   thời gian/thị trường và đơn vị cluster của phép ước lượng CI.

Ngưỡng 3 thuộc policy version v1, không phải tham số tuning theo kết quả.
Muốn đổi tiêu chí phải đăng ký policy/version mới trước chu kỳ kế tiếp.
Biên bản phải lưu hypothesis/version, report IDs, khoảng dữ liệu, baseline,
metric, CI, sample/coverage gates và quyết định reviewer. Giữ cả kết quả thuận
lẫn bất lợi; không chọn lọc ba report xấu để kết luận.

Macro correlation và execution stress hiện là phép đo mô tả, không tự có
holdout CI cho alpha. Không diễn giải correlation < 0 hoặc stress PnL thấp
thành rejected. Phải định nghĩa hypothesis và protocol phù hợp trước; nếu
không còn mục đích nghiên cứu, dùng retired với biên bản vận hành.

## Review thời hạn và retired

Đặt mốc review **90 ngày** từ khi đăng ký study. Nếu chưa đạt gate tối thiểu,
review nguyên nhân/khả năng thu mẫu; có thể gia hạn với kế hoạch hoặc retired.
Không chuyển thành rejected chỉ vì hết 90 ngày. Có thể retired khi dữ liệu
nguồn dừng, lab bị thay thế, hoặc chi phí vận hành không tương xứng. Ghi lý do
và ít nhất một tham chiếu biên bản. retired là trạng thái đóng.

rejected → retired được phép; rejected/retired không trở lại active trên cùng
scope. Giả thuyết sửa đổi cần study/scope mới và dữ liệu chưa từng dùng; đổi
nhãn hoặc scope không xóa bất kỳ khóa holdout nào trong lab.

## Phạm vi report và nơi lưu

Sáu lab/report nghiên cứu chuẩn được gắn nhãn:

| Lab ID | Scope trong report |
| --- | --- |
| entry_policy | strategy_version |
| exit_policy | strategy_version |
| execution | strategy_version |
| regime_evaluation | strategy_version |
| session_breakout | experiment key (version/source/strategy/policy) |
| macro_correlation | exchange |

Luôn sao chép đúng `lifecycle.scope` từ report. Scope này theo registry hiện có,
không tự đại diện mọi biến thể giả thuyết; biên bản review phải nói rõ phạm vi
các candidate. ORB/Fibonacci dùng chung session report, do đó nhãn áp dụng lab
chung; không bác bỏ toàn lab từ một bộ lọc/candidate thất bại.

Report mới chứa annotation lúc tạo. Reader report cũ bổ sung annotation hiện tại
trên bản trả về, không sửa JSON lịch sử hoặc frozen experiment report trong DB.
`lifecycle.updated_at_ms` là thời điểm quyết định quản lý, không phải thời điểm
đo/training. Không có record thì active/revision 0 và updated_at_ms = null.

Quyết định nằm trong learning_metadata, có scope key và receipt theo revision.
State và receipt được ghi trong cùng transaction BEGIN IMMEDIATE; revision
không khớp bị từ chối. Receipt được thêm mới theo ứng dụng, không có trigger
niêm phong chống administrator sửa DB. Metadata hỏng báo lỗi, không ngầm active.

## CLI và giới hạn tự động hóa

Đọc trạng thái (thay SCOPE bằng lifecycle.scope của report):

```sh
python learning_cli.py lab-lifecycle --lab entry_policy --scope SCOPE
```

Ghi quyết định **sau review**, ví dụ retire ở revision 0:

```sh
python learning_cli.py lab-lifecycle --lab entry_policy --scope SCOPE --set-status retired --reason "Study replaced; see review" --evidence-ref review-id --expected-revision 0
```

Rejected cần 3 `--evidence-ref` khác nhau, lý do và revision hiện tại. CLI chỉ
kiểm tra tính đầy đủ/tính duy nhất của tham chiếu và chuyển trạng thái; **không
đọc report để tự chứng minh CI, independence hoặc gates**. Reviewer chịu trách
nhiệm kiểm chứng tiêu chí trên. `decision_source=operator_review` làm rõ điều đó.
Lệnh này không chạy lab, tải thị trường, promote hay thay đổi runtime config.
Bản nâng cấp không ghi quyết định lên DB vận hành và không reject/retire lab nào.

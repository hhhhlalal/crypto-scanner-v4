# Alpha.38–40 · Thử nghiệm WAVE trên sổ PAPER riêng

Bản này triển khai phần mềm cho mục 07–10 của [kế hoạch](ALPHA_37_40_PLAN.md). Còn chờ nghiệm thu trên máy thu thập, cửa sổ dữ liệu mới và quyết định thủ công. Giữ A. Không gửi lệnh lên sàn, thay mô hình đang chạy hay đổi cấu hình VPS bằng các lệnh bên dưới.

## Trình tự vận hành

1. Hoàn thành [đối chiếu Alpha.37B](ALPHA_37B.md) với phiên đo nền và phiên đo đầy đủ. Quan sát 24–48 giờ trên PAPER. Nếu p95 tăng quá 10% ở cùng nhóm tải, có sai khác về lệnh, thiếu sự kiện vốn hay lệch sổ, dừng đo. Giữ lại các tệp và quay lui theo hướng dẫn 37B.
2. Dùng bản sao SQLite nhất quán của sổ PAPER và nhật ký cùng phiên. Giữ nến, dữ liệu funding, quy tắc sàn và các bảng quyết định. Tệp rút gọn thiếu nến không đủ để so sánh. Nhật ký mới bổ sung ảnh chụp các lệnh chờ bị chặn. Bản 37B cũ chỉ có ID lệnh chặn sẽ thiếu bằng chứng cho K9.
3. Chạy thử ngoại tuyến trên dữ liệu phát triển. Khi đủ điều kiện, khóa kỳ mới trước khi thu mẫu xác nhận. Chỉ xem chất lượng ở ngày 14. Dùng lệnh đánh giá đúng một lần sau kỳ đã khóa. Không dùng lại dữ liệu đã xem để chọn tham số hoặc đổi điểm kết thúc.
4. Giữ ảnh chụp định kỳ trước khi bộ ghi 37B dọn dữ liệu sau 35 ngày hoặc đạt [trần nhật ký đã cấu hình](ALPHA_44A.md). Có thể lặp `--journal` cho các phần lưu trữ. Lô trùng ID và nội dung chỉ được tính một lần. Hai phiên bản khác nhau của cùng một lô sẽ làm lệnh dừng. Các báo cáo và tệp khóa cục bộ nên đặt dưới `reports/` đã được Git bỏ qua.

## Phát lại và đo hiệu năng

Các ví dụ dùng Bash tại thư mục gốc của repo. Đặt `FROM_MS` và `TO_MS` theo mili giây UTC trong quá khứ. Khoảng phân tích bao gồm thời điểm đầu và loại thời điểm cuối. Khi dùng dữ liệu cũ, truyền đúng `--strategy` và `--policy` cho lệnh report hoặc ml.

```bash
mkdir -p reports
DB=data/paper-copy.db
OBS=data/trial-observations.db
python -m learning.paper_lab report --db "$DB" --journal "$OBS" --start-ms "$FROM_MS" --end-ms "$TO_MS" --policy rr-adaptive-exit-v1 > reports/books.json
python -m learning.paper_lab ml --db "$DB" --journal "$OBS" --start-ms "$FROM_MS" --end-ms "$TO_MS" --policy rr-adaptive-exit-v1 > reports/ml.json
python -m learning.paper_lab cache --db "$DB" --start-ms "$FROM_MS" --end-ms "$TO_MS" --cycles 24 --symbols 8 > reports/cache.json
```

Dùng `report --only T1` nếu thiếu tài nguyên. Thêm `--stress` để phát lại với chi phí và độ trễ cao hơn. Lệnh report không có quyền đề xuất nâng cấp. Nếu thiếu nhật ký thì không thể đo tác động T1 hay K9 một cách đáng tin cậy. Kiểm tra `scope`, `parity`, `unknown` và `reasons` trước khi xem PnL. Mục `source` mô tả cả bản chụp, `scope` chỉ tính cửa sổ đã chọn. Chỉ lấy WAVE 15m có đủ thời gian theo dõi đến hết chân trời đã định. Các lệnh còn non được loại theo thời gian, kể cả khi đã chốt sớm.

| Sổ | Quy tắc duy nhất thay đổi |
|---|---|
| A | Phát lại theo dữ liệu đã lưu và chạy lặp để kiểm tra tính xác định. So từng ID, thời điểm, giá, R và dòng tiền với sổ gốc. |
| T1 | Loại TradFi theo thông tin sàn lúc đăng ký. Giữ và đếm riêng nhóm chưa rõ. |
| K2 | Tại giá đóng xác nhận đúng bước giá, chỉ nhận chi phí dự phóng tối đa 0,20R. Tính hai chiều phí và trượt giá theo spread cùng funding dự kiến trong 3 giờ. Không cộng lợi ích từ funding dự báo âm. |
| K3 | Khi chia được lượng, chỉ dời SL về hòa vốn sau chốt một phần và đạt ít nhất 1R. Stop có hiệu lực từ nến sau. Nếu không chia được, dùng quy tắc A. Tách gap khỏi PnL. |
| K9_0 | Xét lại setup bị chặn sau khi đã nhận đủ các nến đến hạn gốc và xác minh lệnh cũ không khớp, kể cả nến cuối. |
| K9 | So với K9_0 và A. Chỉ thay một lần khi cùng sàn, mã, chiều, còn nến hợp lệ và chưa chạm. Giữ hạn cũ, chặn trùng nếu cùng ý định được đăng ký muộn. Xem danh sách ID trong `changes.trace`. |

Mỗi sổ sử dụng bộ cấp vốn hiện có trên cơ sở dữ liệu tạm, bắt đầu với 100 USDT, trần rủi ro 1%, ký quỹ 2,2%, tham gia độ sâu 1%, giới hạn tương quan và một vị thế mỗi mã. Không DCA. Chốt, giải phóng vốn và tính số dư theo thứ tự thời gian. `daily` ghi ngày UTC tính từ epoch, tiền đã quyết toán và thay đổi tài sản theo giá đánh dấu ở các mốc nến. Không suy khớp SCALP từ OHLCV. Thiếu đối soát funding, giá đánh dấu hay dữ liệu thay lệnh sẽ chặn xét duyệt tương ứng. Các sổ là phát lại trên luồng đã quan sát, không thể dựng các setup chưa từng được scanner ghi.

Lệnh ml dùng nhãn hướng 12 giờ của 37B, tách 20% cuối theo thời gian, bỏ nhãn chưa biết tại mốc cắt và chỉ chuẩn hóa trên tập học. Mô hình logistic lưu hệ số, nguồn và Brier trong báo cáo. Tối thiểu 500 mẫu học và 30 ngày hoặc ngưỡng cao hơn trong cấu hình. Phần khớp và lợi nhuận sau phí dùng kiểm thử cuốn chiếu hiện có với ngưỡng riêng. Không ghi registry. Lệnh cache dùng cùng bộ nến đã đóng và đã nhận ở hai lượt, kiểm tra kết quả TA và thứ hạng theo điểm TA. Mục tiêu giảm 20% p95 trên ít nhất 20 lượt phút 0 chỉ là phép đo phần TA. Cần đo riêng toàn chu kỳ trước khi đổi scanner.

## Đăng ký và đánh giá Alpha.40

Đối chiếu cấu hình thật với [Alpha.37B](ALPHA_37B.md). Cả tiến trình thu và tiến trình đánh giá phải nhận đúng SHA 40 ký tự của bản thu trong `SCANNER_COMMIT_SHA`. Các giá trị sau minh họa môi trường nghiên cứu độc lập. Không sao chép đè cấu hình vận hành.

```bash
export SCANNER_COMMIT_SHA="$(git rev-parse HEAD)"
export LEARNING_AUTO_PROMOTE=false POLICY_GOVERNANCE_AUTO_DAILY=false
export PLAN_POLICY_VERSION=rr-adaptive-exit-v1 MIN_NET_RR=1.2 WAVE_MIN_ZONE_ATR=0.10
export PLAN_PARTIAL_TP_R=0.8 PLAN_PARTIAL_TP_FRACTION=0.5 PLAN_REQUIRE_RETEST_CONFIRMATION=true
export PLAN_PARTIAL_REMAINDER_COSTS=true SCALP_CAPITAL_PREFLIGHT=true
export PAPER_ACCOUNT_CORRELATION_LIMIT_ENABLED=true PAPER_ACCOUNT_CORRELATION_FAIL_CLOSED=true
LOCK=reports/wave-trial.json
python -m learning.paper_lab register --lock "$LOCK" --start-ms "$START_MS" --end-ms "$END_MS" --min-lift "$LIFT" --daily-cost "$COST"
```

Lệnh đăng ký kiểm tra cả mốc chốt khởi điểm 0,8R, tỷ lệ 50%, khung WAVE 15m, một lệnh mỗi mã, số dư khởi điểm 100 USDT và các trần vốn của A. Cấu hình sai sẽ bị từ chối trước khi ghi tệp.

Chọn hai mốc 00:00 UTC trong tương lai, cách nhau 30–365 ngày. `LIFT` là mức cải thiện tối thiểu dương đã quyết định trước, `COST` là chi phí vận hành mỗi ngày không âm, cùng đơn vị USDT/ngày. Lưu giá trị `sha256` được in ra ở nơi độc lập với tệp khóa và gán cho `DIGEST`. Không chỉnh tệp sau khi đăng ký.

```bash
python -m learning.paper_lab quality --lock "$LOCK" --digest "$DIGEST" --db "$DB" --journal "$OBS"
python -m learning.paper_lab evaluate --lock "$LOCK" --digest "$DIGEST" --db "$DB" --journal "$OBS"
```

Lệnh quality chỉ trả độ phủ và số lượng trong 14 ngày đầu. Lệnh evaluate chỉ chạy khi đã hết hạn. Biên bản `<digest>.result.json` nằm cạnh tệp khóa, được tạo độc quyền và chứa cả hai lượt phát lại. Đây là kiểm soát tại thư mục làm việc. Người giữ tệp vẫn phải bảo quản biên bản và dấu thời gian độc lập. Không xóa biên bản để thử lại.

### Cách đọc quyết định

- Mỗi nhánh cần ít nhất 200 vị thế đóng được cấp vốn và 30 ngày có quyết toán. Kiểm tra cả ngày không giao dịch, độ phủ nhật ký, nến, phiên bản, cài đặt và sổ vốn. Không quy dữ liệu thiếu thành 0.
- Chỉ số chính là USDT ròng đã quyết toán mỗi ngày UTC sau chi phí. Có 4 kiểm tra tuyệt đối và 5 so sánh ghép cặp. Mỗi kiểm tra dùng mức 0,05/9, 4.096 lần lấy mẫu lại theo khối 7 ngày và cận dưới bảo thủ hơn giữa bootstrap vòng và kiểm định t theo khối rời. Các phép tính dựa vào giả định phụ thuộc theo thời gian ở mức hữu hạn. Không bảo đảm độ phủ với mọi thị trường.
- Thử 1.000 chuỗi kỳ vọng 0 cho từng trường hợp số nguyên, phụ thuộc và lệch trái. Nếu tỷ lệ báo dương sai vượt 0,05/9 ở bất kỳ nhóm nào, giữ A. Không chọn lại thời hạn sau khi nhìn thấy kết quả.
- Cận dưới tuyệt đối phải dương và cận dưới chênh lệch phải vượt LIFT. Đòi sụt giảm tối đa 10%, CVaR ngày 95% tối đa 5%. Lượt bất lợi tăng 1 bps phí và 2 bps trượt giá mỗi chiều, trễ một nến và giảm nửa độ sâu. Vẫn cần dương và vượt đối chứng.
- `hold_A` giữ cấu hình hiện tại. `manual_paper_review` chỉ chuyển sang xem xét thủ công trên PAPER. Không tự kích hoạt bất kỳ nhánh nào. Kết quả thử nghiệm không chứng minh lợi nhuận thật.

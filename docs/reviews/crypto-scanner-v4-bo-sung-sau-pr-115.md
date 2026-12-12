# Crypto Scanner V4 · Bổ sung kế hoạch sau PR #115

**12/12/2026 · Tiếp tục mô phỏng, tạm dừng tự động thay mô hình**

Đối chiếu [64 commit, 108 tệp thay đổi](https://github.com/hhhhlalal/crypto-scanner-v4/compare/5522e64f5bc8be91e6aee7392ebc884a8703c525...ed0e112aa55ded4732148c10c68257091793d1d9) từ bản kế hoạch `5522e64` đến [`ed0e112`](https://github.com/hhhhlalal/crypto-scanner-v4/commit/ed0e112aa55ded4732148c10c68257091793d1d9). Đọc cùng [docs/reviews/crypto-scanner-v4-ke-hoach-nang-cap.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/docs/reviews/crypto-scanner-v4-ke-hoach-nang-cap.md) và [docs/reviews/phan-chia-cong-viec.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/docs/reviews/phan-chia-cong-viec.md). Các đường dẫn bên dưới cố định theo phiên bản đã kiểm tra.

**Ưu tiên ngay** là sửa việc bỏ ngày lỗ, đối soát funding đến trễ, gắn kết quả với đúng ứng viên và dùng một cách tính vị thế còn mở. Có thể tiếp tục thu dữ liệu công khai và chạy paper cô lập. Tạm giữ nguyên hạn mức, tắt tự động thay mô hình đang dùng và hoãn tối ưu tham số A1–A5 đến khi qua các kiểm tra liên quan.

Tất cả số tiền, tỷ suất và điểm mô hình bên dưới đến từ ca kiểm tra nhân tạo. Chưa có đủ bằng chứng trong lần rà soát này để kết luận hệ thống có lãi hoặc lỗ trên thị trường thật. Một lỗi có thể làm sai phép đo dù chưa rõ nó xuất hiện bao nhiêu lần trên dữ liệu của bạn.

## 1. Giữ lại những thay đổi đã có tác dụng

| Phần đã làm | Bằng chứng kiểm tra | Việc nên giữ |
|---|---|---|
| C1 · Đánh giá theo vốn | 200 tín hiệu, 80 lệnh được cấp vốn trong 20 ngày. Dù kết quả là −10,26% hay +18,68%, cả hai đều trả `INSUFFICIENT_DATA`. Thiếu các kỳ kiểm định cũng bị chặn | Giữ [learning/decision_gate.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/decision_gate.py#L148) và chuỗi lợi nhuận danh mục theo ngày ở [learning/backtest.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/backtest.py#L172) |
| C2–C5 · Tách thời gian, giá và funding | Đổi cú sốc sau mốc chia vẫn chọn 20 ngày ở ca C2. Chuỗi giá 100 → thiếu → 80 ghi nhận khoản giảm 20% khi có giá. Quyết định 11h37 vào kỳ 12h, chưa có giá thoát thì chưa tất toán. Thiếu kỳ funding giữa chuỗi trả về chưa biết | Giữ các ca này, mở rộng sang mất dữ liệu cuối chuỗi và nhiều mã ở R1 |
| C6–C8 · Chốt từng phần và phân bổ | Tỷ lệ 0 được giữ. Khối lượng 0,3 với bước 0,1 chỉ chốt 0,1 khi yêu cầu 50%. Thiếu thông số thì chỉ nghiên cứu. Hai mã tăng đều, tỷ trọng 50/50 không phát sinh giao dịch thừa | Giữ kiểm tra theo bước khối lượng, quy tắc sàn và giá khớp. C7 vẫn cảnh báo điểm hòa vốn rất cao |
| #102–#111 · Đánh giá thực thi | Đã có đo biến động giá sau khớp, phát lại hai tài khoản, xếp hạng, hiệu chuẩn xác suất, kiểm tra lỗ khi giá nhảy và đăng ký scalp sau swing trong HYBRID | Giữ các mô-đun, bổ sung kiểm tra nối từ cơ hội đến quyết định, tiền và báo cáo |
| #112–#113 · Dữ liệu và khôi phục | Chạy riêng bốn ca giữ tín hiệu cũ, khởi động lại ở ba điểm, phát trùng, sổ có vị thế và sổ trống đều qua | Đóng việc thu tín hiệu cũ trong phạm vi đã kiểm tra. Bổ sung kiểm tra sau chốt một phần, dữ liệu đến trễ và đọc báo cáo |

**#114 và #115.** Đã có so sánh các mức vốn và [docs/reviews/bao-cao-dot-c.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/docs/reviews/bao-cao-dot-c.md). Báo cáo đợt C ghi nhận 1.635 kiểm thử đạt trên nhánh #114, đồng thời để trống các số liệu kinh tế chưa đo trên dữ liệu thật. Nên tiếp tục giữ cách báo cáo đó, cập nhật trạng thái #114 đã gộp và mở lại phần nghiệm thu liên quan R2–R4. Con số 1.635 là số do tác giả báo cáo.

## 2. Phân công đề xuất

P0 chặn việc dùng kết quả bị ảnh hưởng để chọn chiến lược hoặc tăng rủi ro. P1 cần xong trước khi công bố so sánh tương ứng hoặc mở rộng tải. Đây là đề xuất để hai agent ghép vào kế hoạch đang có.

| Mã | Ưu tiên | Phụ trách chính | Điều kiện nghiệm thu ngắn |
|---|---|---|---|
| R1 | P0 | Agent 2 | Không mất phiên, thiếu dữ liệu mã không giữ không đổi lãi lỗ, thiếu dữ liệu thiết yếu chặn `GO` |
| R2 | P0 | Agent 2 làm sổ, Agent 1 kiểm tra hai nhánh | Tiền theo lệnh khớp số tài khoản. Lịch sử quyết định giữ nguyên sau khi bổ sung funding |
| R3 | P0 với xếp hạng và ML | Agent 1 | Đảo thứ tự bản ghi khi quyết định giữ nguyên không đổi phương pháp, điểm dự báo hay lãi lỗ |
| R4 | P0 | Agent 1, phối hợp Agent 2 về ký quỹ | Đọc báo cáo không ghi đỉnh vốn. Giá nhảy bất lợi không làm tăng vốn giả định |
| R5 | P0 | Agent 2 | Nến ở tương lai không được cấp vốn. Lỗi bước swing có kết quả rõ trong HYBRID |
| R6 | P1 | Agent 1 | Vốn theo thời gian khớp sự kiện giữ và nhả ký quỹ |
| R7 | P0 trước đổi mô hình | Agent 1 | Phát hiện thay đổi mã tính tiền, mô hình hoặc hiệu chuẩn trước khi dùng |
| R8 | P1 | Agent 1 sau R2 và R4 | Đo chi phí theo quy mô, đối chiếu lại sau tối ưu và khởi động lại |
| R9 | P1 trước thí nghiệm nhiều mức vốn | Agent 1 dùng dữ liệu hợp đồng của Agent 2 | Quy tắc thiếu hoặc chưa có hiệu lực không thể chứng nhận rổ khả thi |

**Có thể bắt đầu song song** bằng R1 và R4. Thống nhất cấu trúc kết quả theo lệnh của R2 trước khi cả hai sửa phần đối soát. Mỗi PR thêm ca tái hiện thất bại trên bản gốc, kết quả sau sửa và đường quay lui. Tiếp tục quy ước nhánh, PR nháp và CI Linux/Windows ở tài liệu phân công.

## 3. Những lỗi có thể làm sai kết quả đánh giá

### R1 · Backtest bỏ cả phiên lỗ vì một ô funding trống

[learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/rule_portfolio.py#L156) dùng `bfill` để quyết định có giá về sau, rồi đặt khối lượng về 0 khi chưa biết lợi nhuận kỳ tiếp theo. Ở [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/rule_portfolio.py#L180), `funding_known.all(axis=1)` buộc mọi mã đều có funding. `frame.loc[complete]` xóa cả hàng trước khi [learning/rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/rule_portfolio.py#L279) đếm thiếu giá. [learning/trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/trend_research.py#L394) cũng gọi hàm mô phỏng này.

**Ca kiểm tra** có 400 ngày, chia tại ngày 200, động lượng 20 ngày và cú sốc giảm giá ở ngày 310. Ngay trước cú sốc, tỷ trọng A bằng 0,5 và B bằng 0.

| Thay đổi duy nhất | Số kỳ ngoài mẫu | Lợi nhuận ngoài mẫu | Kết luận hiện tại | Kết quả cần đạt |
|---|---:|---:|---|---|
| Đủ dữ liệu | 199 | −14,1759% | `NO_GO` | Giữ làm đối chứng |
| Thiếu funding B ngày 310 | 198 | +7,1452% | `GO` | Khớp đối chứng cả 199 kỳ |
| Thiếu funding A ngày 310 | 198 | +7,1452% | `GO` | Giữ biến động giá đã biết, đánh dấu funding chờ và chặn kết luận |

Một ca chỉ có A, đặt giá cuối bằng 60% giá liền trước. Khi thiếu giá cuối, số kỳ thiếu giá thoát được báo bằng 0 và `NO_GO` −26,22% đổi thành `GO` +22,97%. Đây là lỗi về tính đầy đủ của dữ liệu. Khi giá thật chưa biết, cũng chưa thể biết khoản lỗ thực tế.

**Sửa và nghiệm thu**

1. Lập lịch kỳ dự kiến trước khi tính. Chỉ loại hàng cuối vốn chưa có kỳ kế tiếp theo thiết kế. Mỗi kỳ còn lại phải có trạng thái đầy đủ, chờ hoặc không áp dụng. Ghi riêng khoản giá, phí, funding và lý do thiếu.
2. Xác định vị thế từ thông tin tại lúc quyết định, rồi giữ qua khoảng trống. Chỉ yêu cầu funding với lượng thực giữ tại kỳ thanh toán. Không điền 0 cho nghĩa vụ chưa biết. Tách dữ liệu dùng tạo tín hiệu carry khỏi dữ liệu dùng thu tiền.
3. Hủy niêm yết cần sự kiện tất toán có nguồn. Khi còn phơi nhiễm chưa định giá, chặn cả chọn tham số lẫn kết luận ngoài mẫu. Hiển thị độ phủ trước mọi bộ lọc.
4. So sánh mọi đoạn đầu của chuỗi với chính nó sau khi nối dữ liệu tương lai. Với giá A `[100,100,∅,∅,95,95]`, B luôn 100, tỷ trọng A `[0,1,0,0,0,0]`, thay hai giá 95 cuối bằng trống làm phí trước mốc chỉ số 4 đổi từ 7 về 0 điểm cơ bản. Sau sửa, phí và quyết định trước mốc phải bất biến. Chạy cho cả rule và trend.

### R2 · Funding đổi lệnh thắng thành thua, thống kê vẫn tính thắng

[learning/funding_settlement.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/funding_settlement.py#L135) ghi thanh toán và bút toán đảo ước tính vào sổ, sau đó cập nhật tài khoản. [learning/_portfolio_reporting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_portfolio_reporting.py#L236) và [learning/_portfolio_risk_gates.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_portfolio_risk_gates.py#L104) vẫn đọc lãi lỗ tại lúc đóng vị thế. [learning/opportunity_accounting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_accounting.py#L149) đã nhận ra sai lệch theo lệnh. Giữ kiểm tra này.

| Một lệnh LONG, vốn đầu 100 USDT | Giá trị đo được |
|---|---:|
| Lãi ước tính khi đóng ở giờ 20 | +0,087493 USDT |
| Chênh lệch khi nhận ba kỳ funding ở giờ 27 | −0,111200 USDT |
| Lãi lỗ sau tất toán | −0,023708 USDT |
| Số lệnh thắng báo cáo | 1 |
| Đối soát cấp tài khoản / cấp nhánh | Đạt / sai |

Cùng truy vấn giờ 21, số dư từ 100,087493 đổi thành 99,976292 sau khi nhập dữ liệu muộn. Truy vấn [learning/account_ledger.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/account_ledger.py#L178) với `as_of_ms=t, known_by_ms=t` vẫn cho 100,087493. Việc tính lại kết quả kế toán là hợp lệ. Dùng kết quả đó để mô phỏng quyết định cũ sẽ đưa thông tin tương lai vào quá khứ.

- Giữ nguyên các sự kiện gốc. Tạo hai cách đọc có tên rõ ràng, một theo thông tin đã biết lúc quyết định và một sau điều chỉnh. Áp dụng cùng quy ước cho vốn, đỉnh, lỗ ngày, chuỗi thua, thống kê, nhãn mô hình và hai nhánh phát lại.
- Khi funding tới, chạy đối soát theo đồng hồ phát lại kể cả khi không có lệnh mới. Thay thời gian máy ở [learning/_portfolio_reporting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_portfolio_reporting.py#L139) bằng tham số trong replay. Gửi lại cùng sự kiện, khởi động lại hoặc đổi giờ chạy không được cộng tiền hai lần. Kiểm tra qua ngày UTC và lệnh đã chốt một phần.
- [learning/binance_vision.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/binance_vision.py#L148) có thể chỉ cung cấp mức funding. [learning/_store_market_data.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_store_market_data.py#L142) bỏ bản ghi trùng. Khi nhập bốn kỳ thiếu mark rồi nhập lại có mark, cả bốn vẫn trống. Lưu phiên bản bổ sung kèm nguồn và thời điểm biết, xử lý xung đột minh bạch, kiểm tra lịch riêng từng hợp đồng. Chỉ công nhận tất toán khi đủ bằng chứng.
- Nghiệm thu với dung sai 0,000001 USDT. Sau tất toán ca trên phải có một lệnh thua, không còn chênh lệch cấp nhánh. Phát lại tới giờ 21 vẫn thấy con số đã biết khi ấy.

### R3 · Một cơ hội có nhiều ứng viên, xác suất bị lấy nhầm

[learning/market_producers.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/market_producers.py#L126) dùng một `opportunity_id` cho ba phương pháp và hai chiều, mỗi ứng viên có `candidate_id` riêng. [learning/opportunity_accounting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_accounting.py#L135) chọn trạng thái tiến xa nhất nhưng lấy phương pháp của bản ghi đầu tiên. [learning/probability_evaluation.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/probability_evaluation.py#L208) cũng giữ dự báo đầu tiên theo mã cơ hội.

| Thứ tự bản ghi | Cách đã khớp | Phương pháp báo cáo | Lãi ròng USDT | Brier cho sự kiện khớp |
|---|---|---|---:|---:|
| Từ chối 0,1 trước, nhận 0,9 sau | order_flow | sweep_reclaim | +1,6299922 | 0,81 |
| Nhận 0,9 trước, từ chối 0,1 sau | order_flow | order_flow | +1,6299922 | 0,01 |

Với kết quả khớp bằng 1, điểm đúng của ứng viên được chọn là `(0,9 − 1)² = 0,01`. Sai lệch này đủ làm thay đổi cách đánh giá mô hình mà không đổi một đồng tiền nào.

- Lưu quan hệ từ `opportunity_id` sang `candidate_id`, nhánh, quyết định, lệnh, phiên bản dự báo và mục tiêu. Kết quả cấp cơ hội được tổng hợp sau khi đã xác định ứng viên. Nếu không biết bản ghi nào được chọn, báo thiếu liên kết. Không gán nhãn trượt khớp cho ứng viên chưa từng được gửi đi.
- Kiểm tra hoán vị khi giữ nguyên người thắng, ứng viên trùng, hai chiều, nhiều lệnh, không chọn và đổi mô hình. Không buộc bất biến khi chính sách thật sự dùng thứ tự đến để quyết định.
- [learning/opportunity_accounting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_accounting.py#L252) gọi dữ liệu đầy đủ ngay cả khi chỉ có hạng 6/30. Yêu cầu đối chiếu toàn bộ hạng và số lượng duy nhất trong từng chu kỳ. Thiếu thì giới hạn kết luận ở phần quan sát được.
- [learning/opportunity_ranking.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_ranking.py#L116) cho điểm thiếu xuống cuối. Khi chỉ có một ứng viên thiếu điểm, ca kiểm tra vẫn có một lệnh được cấp vốn. Tách nhánh dự phòng theo thứ tự đến khỏi nhánh đánh giá mô hình. Báo tỷ lệ thiếu điểm, số lệnh dự phòng và kết quả đứng ngoài.
- Ghi dự báo ngay lúc ra quyết định. [ops/research_capture.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/ops/research_capture.py#L30) đã lưu nhận dạng và giá nhưng chưa chuyển đủ điểm xếp hạng, xác suất, hạng và tổng ứng viên. Cần chứng minh đường đi từ dữ liệu thật tới báo cáo trước khi so mô hình.

### R4 · Báo cáo ghi vào sổ, ký quỹ lệch và kịch bản xấu có thể tăng vốn

**PR #113.** [learning/risk_exposure.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/risk_exposure.py#L37) gọi [learning/_portfolio_equity.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_portfolio_equity.py#L216). Khi có đỉnh mới, hàm này ghi vào cả `paper_equity_peaks` và `paper_accounts`. Trong ca kiểm tra, một lần gọi `exposure()` làm số dòng đỉnh tăng từ 0 lên 1 và đỉnh vốn tăng từ 100 lên 100,069. Mở kết nối khác vẫn thấy thay đổi. Việc gọi báo cáo có thể ảnh hưởng đỉnh tham chiếu dùng cho kiểm soát rủi ro.

Sau chốt 50% từ 0,4 còn 0,2, báo cáo LONG vẫn hiển thị danh nghĩa 40 và ký quỹ 2,2 USDT. Theo giá vào 100, phần còn lại là 20 USDT, và [learning/margin_release.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/margin_release.py#L40) cho ký quỹ còn giữ 1,1 USDT. Ngay trong báo cáo, `margin_ratio` đã dùng 1,1. Tách danh nghĩa ban đầu, danh nghĩa đang mở theo giá chỉ định, rủi ro cấp lúc vào và lỗ còn có thể chịu.

**PR #109.** Ở [learning/stress_loss.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/stress_loss.py#L97), nhập trực tiếp giá đánh dấu 98 và vốn 99,60 vào hàm tính cho LONG có stop ban đầu 99,8, gap 50 điểm cơ bản. Giá thoát giả định 99,301 tốt hơn mức 98. Vốn sau cú sốc lên 99,846298. Đây là kiểm tra công thức với trạng thái được tiêm vào, chưa chứng minh bộ khớp thực tế tạo ra trạng thái đó. Báo cáo ở [learning/risk_exposure.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/risk_exposure.py#L62) cũng tính độc lập công thức này.

**Cần sửa chung**

1. Tách hàm tính trạng thái thuần đọc khỏi ghi nhận đỉnh. Chỉ ghi đỉnh tại sự kiện tài khoản xác định trước. Chạy báo cáo với `PRAGMA query_only=ON` từ lần đầu có đỉnh mới. So hai lần phát lại có và không mở báo cáo, yêu cầu cùng đỉnh, quyết định và sổ.
2. Dùng chung khối lượng còn lại, ký quỹ thực giữ và stop đang hiệu lực tại mốc xét. Nếu muốn thử stop ban đầu như kịch bản riêng, ghi tên rõ. [learning/account_ledger.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/account_ledger.py#L227) còn dự phòng phí thoát theo danh nghĩa ban đầu. Kiểm tra phí phần đã chốt để không trừ hai lần.
3. Với LONG, giá thoát bất lợi lấy mức thấp hơn giữa giá bán khả thi và giá stop sau gap. Với SHORT lấy mức cao hơn giữa giá mua khả thi và stop sau gap. Cùng giả định chi phí và thanh khoản, kịch bản sốc không được tốt hơn đóng ngay. Kiểm tra cả hai chiều, giá đã xuyên stop, lệnh khớp một phần và thiếu độ sâu. Thiếu giá đáng tin thì chặn mở thêm, vẫn cho giảm rủi ro.
4. Tách kiểm tra sơ bộ theo ngân sách rủi ro khỏi kiểm tra cuối theo kích thước sau làm tròn, giá thực thi và chi phí. So sánh cổng vào lệnh với báo cáo trên cùng trạng thái và tham số.

### R5 · Tín hiệu tương lai có thể qua đăng ký scalp

[learning/_setup_registration.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_setup_registration.py#L453) và [learning/signal_clock.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/signal_clock.py#L90) ghi hai đồng hồ. Khi TA đúng giờ, nến 5 phút đóng lúc quyết định và nến 1 phút được khai báo đóng sau 60 giây, nhật ký có `future / fresh / registered`. Báo giá sau một giây làm vị thế paper chuyển sang `OPEN`. Ca này kiểm tra đầu vào của hàm đăng ký. Chưa đo tần suất scanner phát ra tín hiệu như vậy.

- Giữ cơ chế thu tín hiệu cũ của [learning/scalp_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/scalp_research.py#L28). Tách cờ được ghi để nghiên cứu với cờ được cấp vốn. Nếu bất kỳ dữ liệu bắt buộc nào đến từ tương lai, không cấp vốn và ghi lý do. Với dữ liệu cũ hoặc thiếu, khai báo chính sách từng chiến lược và kiểm tra từng khung thực sự được dùng.
- Cùng mốc TA nhưng có nến nhỏ mới sau 120 giây, đăng ký sau khi đóng lệnh cũ bị `same_intent`. Chốt rõ một quyết định mỗi cửa sổ TA hay mỗi tín hiệu nhỏ. Ghi số bị trùng trước khi đổi khóa để tránh tăng tần suất ngoài ý muốn.
- [scanner_core.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/scanner_core.py#L903) đã gọi đăng ký scalp trong HYBRID sau swing. Nếu `record_cycle` phát sinh ngoại lệ, nhánh scalp vẫn có thể chạy. Bổ sung ca lỗi giữa hai bước và khi thử lại. Khi chưa xác nhận ưu tiên cùng mã, giữ cảnh báo và tạm dừng cấp vốn cho cơ hội xung đột.

## 4. Bổ sung hạ tầng và tính lặp lại

### R6 · Tính vốn bị giữ theo từng khoảng

[learning/opportunity_accounting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_accounting.py#L179) lấy toàn bộ ký quỹ ban đầu nhân thời gian giữ. Ca vào ở giây thứ nhất, ký quỹ 2,2 USDT, nhả 50% ở giờ 4 và đóng ở giờ 20 cho **43,999389 USDT·giờ**. Tính theo sổ là `2,2 × (4 − 1/3600) + 1,1 × 16 = 26,399389`. Mẫu số hiệu suất vốn cao hơn khoảng 66,7%. Lỗi này trực tiếp ảnh hưởng cách so sánh hiệu quả sử dụng vốn.

Tích phân số tiền đang giữ qua từng `RESERVE` và `RELEASE`. Cắt ở mốc báo cáo, kiểm tra trước và sau khi chốt, tắt nhả ký quỹ, sự kiện trùng và vị thế chưa đóng. Hai nhánh phải dùng cùng quy tắc.

### R7 · Khóa đầy đủ mã và mô hình dùng trong lần chạy

- [learning/research_cohort.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/research_cohort.py#L24) có danh sách tệp cố định. Trong bản sao tạm, thay riêng nội dung `funding_settlement.py`, `account_ledger.py`, `opportunity_ranking.py` hoặc `partial_exit.py` không đổi dấu vân tay. Thay `risk_engine.py` thì có đổi. `stress_loss.py` cũng nằm ngoài danh sách ở bản được rà soát.
- [learning/trainer.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/trainer.py#L142) lưu cả mô hình chính và `.xgb`, phần hiệu chuẩn nằm trong metadata. [learning/trainer.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/trainer.py#L635) chỉ băm tệp chính cho trường model. Quá trình sao chép lần lượt nhiều tệp có thể tạo một phiên bản pha trộn nếu dừng giữa chừng.
- Tạo bảng kê có mã băm cho mã tính toán, cấu hình hiệu lực, dữ liệu, lịch funding, chi phí, thứ tự đặc trưng, cả hai mô hình và hiệu chuẩn. Lưu bằng chứng quyết định tách riêng để tránh vòng tham chiếu mã băm. Kiểm tra trước khi nạp, từ chối tệp thiếu hoặc sai. Ghi một thư mục theo phiên bản rồi đổi con trỏ active trong một thao tác nguyên tử. Giữ phiên bản trước để quay lui.
- Trong lúc chờ, đề xuất `LEARNING_AUTO_PROMOTE=false` vì [config/base.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/config/base.py#L901) có mặc định bật. Chưa thay cấu hình trong repo. Kiểm tra thay từng tệp một, cắt ngang lúc kích hoạt và nạp lại từ tiến trình mới.

### R8 · Giảm công việc lặp lại khi phát lại báo giá

[learning/economic_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/economic_portfolio.py#L526) quét lại mã lệnh đã đóng khi xử lý báo giá và gọi `snapshot` trong vòng sự kiện. [learning/_portfolio_reporting.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/_portfolio_reporting.py#L231) và [learning/account_ledger.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/account_ledger.py#L291) có bước tổng hợp lịch sử. Đo riêng `snapshot` trên SQLite tạm, vốn 100 USDT, không có vị thế, chỉ tăng số sự kiện `REJECT` không đổi tiền. Mỗi mức gọi 33 lần, bỏ 3 lần đầu.

| Sự kiện | Trung vị | Phân vị 95 |
|---:|---:|---:|
| 0 | 0,962 ms | 1,125 ms |
| 1.000 | 3,175 ms | 3,475 ms |
| 10.000 | 23,673 ms | 25,703 ms |

Đây là thời gian một hàm trên máy kiểm tra. Cần đo riêng thông lượng thực tế và độ trễ đầu cuối trước khi quyết định đổi cơ sở dữ liệu.

1. Trả danh sách lệnh vừa đóng từ bộ xử lý sự kiện. Cập nhật trạng thái phục vụ quyết định trong cùng giao dịch với con trỏ sổ. Dựng báo cáo đầy đủ theo yêu cầu. Khi sửa dữ liệu muộn, tính lại phần bị ảnh hưởng theo từng cách đọc của R2.
2. Đo độ dài hàng đợi, trễ từ nhận giá đến quyết định, trễ ghi, số lần khóa, dung lượng WAL và tốc độ phát lại. SQLite WAL chỉ cho một bên ghi tại một thời điểm. Thử một hàng đợi ghi có giới hạn, giữ thứ tự sự kiện và không bỏ báo giá có thể làm khớp lệnh.
3. Chạy 1.000, 10.000 và 100.000 sự kiện có khớp, thoát, funding, mất kết nối, khoảng trống và khởi động lại. Báo p50/p95/p99, CPU, bộ nhớ và số truy vấn. Kết quả tiền, đỉnh vốn, thứ tự quyết định phải khớp cách tính lại từ đầu. Chỉ đổi kiến trúc khi phép đo còn vượt ngân sách độ trễ đã định.

### R9 · Khả năng cấp vốn phụ thuộc quy tắc có hiệu lực tại ngày xét

Đã chạy [learning/capital_levels.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/capital_levels.py#L58) từ #114. Với lệnh kiểm tra có giá trị tối thiểu 20 USDT, vốn 5 không cấp được lệnh, các mức 50, 100, 1.000 đều có một lệnh, cả bốn sổ khớp. Đây là tiến bộ hữu ích để kiểm tra quy mô nhỏ mà không cần thay đòn bẩy.

Với rổ 20 mã cùng giá 100, mỗi bước 0,001, tối thiểu 5 USDT mỗi chân, vốn tối thiểu theo ràng buộc này là 100. Khi truyền quy tắc có thời điểm 2.000 cho quyết định lúc 1.000, cả 20 chân vẫn được báo khả thi. Khi chỉ truyền bước khối lượng, hàm suy ra vốn tối thiểu toàn rổ là **2 USDT**. Tài liệu hiện giao việc chuẩn bị quy tắc đúng thời điểm cho bên gọi. Cần kiểm tra điều kiện này bằng mã trước khi cho kết quả đi vào báo cáo kinh tế.

- Tách chế độ ước tính giả định với chế độ kiểm chứng. Chế độ kiểm chứng yêu cầu nguồn, trường bắt buộc, ngày hiệu lực và ngày biết. Thiếu dữ liệu thì trả về chưa thể xác minh. Phân biệt sàn xác nhận không có giới hạn với chưa thu được giới hạn.
- Ghi riêng vốn tối thiểu theo bước lượng và vốn đủ vận hành sau ký quỹ, dự phòng phí, độ sâu, hạn mức và phần vốn đang bận. Với rổ LONG/SHORT, báo mất cân bằng hai phía khi chỉ một số chân khả thi. Không ngầm dồn vốn còn trống sang mã khác.
- [learning/capital_levels.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/capital_levels.py#L133) đang lấy nhánh cơ sở. Khi dùng cho A2, so cả đối chứng và ứng viên tại từng mức vốn với cùng sự kiện, cùng hạn mức và cùng chính sách. Lưu trạng thái dữ liệu và lý do chặn của mỗi nhánh bên cạnh kết quả đối soát tiền.

## 5. Thuật toán nên thử trước khi thêm chỉ báo

**Thử nghiệm ưu tiên cho bộ xếp hạng là cho phép đứng ngoài.** Trong nhánh phát lại có `rank_by=expected_incremental_usdt`, một nhóm chỉ có một ứng viên mang điểm **−0,25 USDT** vẫn được cấp vốn một lần. Không có điểm cũng được cấp vốn một lần. [learning/opportunity_ranking.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_ranking.py#L127) đang chọn theo thứ tự và sức chứa. Chọn tốt nhất trong nhóm vẫn có thể chọn khoản kỳ vọng âm. Kết quả này thuộc nhánh thử nghiệm, chưa chứng minh scanner thật giao dịch như vậy.

| Thứ tự | Thiết kế thử nghiệm | Quy tắc quyết định |
|---|---|---|
| 1 · A1 | Chạy lại động lượng 20 ngày sau R1, cùng tập mã tại từng thời điểm và chi phí với giữ tiền, BTC, rổ đều. Kiểm tra giá tất toán và mã biến mất | Nếu chỉ vượt đối chứng khi bỏ ngày bất lợi, loại kết quả cũ. Nếu lợi thế biến mất sau chi phí hợp lý, dừng phiên bản |
| 2 · A2 | So lần lượt thứ tự đến, quy tắc, quy tắc kết hợp ML 80/20 ở [scoring/orchestrator.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/scoring/orchestrator.py#L99), rồi xếp theo kỳ vọng USDT có và không có quyền đứng ngoài | Cùng dữ liệu, vốn, giới hạn, cửa sổ gom, độ trễ và chi phí. So thêm thứ tự đến tức thời để tách giá của việc chờ. Nếu ML không đổi quyết định, lợi ích giao dịch của ML bằng 0 trên mẫu đó |
| 3 · A4 | Scalp theo đúng giá mua/bán khả thi, so cách thoát hiện tại, chốt hết ở TP1 hoặc giữ đến TP2. Mỗi lần thay một yếu tố và giữ cả vị thế không khớp trong mẫu cơ hội | Ghi biến động giá sau khớp, spread, trượt, phí, funding, độ trễ và tỷ lệ thoát từng cách. Dừng biến thể nếu chi phí ăn hết phần lợi thế |
| Hoãn | A3 và A5, tối ưu hàng loạt, thêm mô hình dự báo hoặc tự đổi chế độ | Chỉ mở lại sau khi những phép đo phụ thuộc đã qua nghiệm thu và có giả thuyết mới được ghi trước |

**Cách triển khai quyền đứng ngoài.** Giữ công thức tại [learning/opportunity_ranking.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/learning/opportunity_ranking.py#L63) khi đầu vào đúng nghĩa. Nhân xác suất khớp với lợi nhuận kỳ vọng sau chi phí khi đã khớp và ngân sách rủi ro khả thi. Không trừ phí hay nhân xác suất hai lần. Thêm lựa chọn tiền mặt giá trị 0, ghi lý do bỏ qua điểm thiếu hoặc không dương. Chỉ thử ngưỡng cao hơn khi có sai số hoặc chi phí cơ hội được ước lượng trên tập phát triển. Không ép quy tắc điểm dương cho tín hiệu có thang điểm khác.

**Vì sao cần xem lại cách thoát scalp.** Với ví dụ LONG của [tests/test_c7_breakeven_geometry.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/tests/test_c7_breakeven_geometry.py), vào 100, SL 99,8, TP1 100,24, TP2 100,384, chốt nửa ở TP1 rồi về giá vào vẫn mất khoảng 0,0201% giá trị danh nghĩa. Nếu chỉ xét ba đường giá của ca này và một nửa số lệnh qua TP1 đến TP2, cần khoảng 81,75% lệnh chạm TP1 mới hòa vốn. Đây là ngưỡng toán học theo giả định, chưa phải tỷ lệ thắng quan sát. Khi đo thật phải tính cả hết hạn, thoát sớm, không khớp và giá nhảy.

**Tiêu chí chung để quyết định giữ hay gỡ**

1. Ghi trước khoảng thời gian, phiên bản, chi phí, tiêu chí dừng, số thử nghiệm, ngưỡng rủi ro và kỳ xác nhận chưa xem. Không dùng lại cửa sổ đã xem để xác nhận. Tiếp tục điều kiện tối thiểu của kế hoạch gốc.
2. Tính theo từng ngày lịch, kể cả ngày không giao dịch. Chỉ tiêu chính là chênh lệch USDT ròng giữa hai nhánh cùng ngày sau chi phí tăng thêm. Báo riêng lãi tuyệt đối sau chi phí hạ tầng, mức sụt giảm, lỗ đuôi, số quyết định khác, vốn bị chiếm, điểm hòa vốn và tỷ lệ thiếu dữ liệu.
3. Lấy mẫu lại theo khối ngày cho chênh lệch ghép cặp, báo khoảng tin cậy và độ nhạy khi loại từng cụm mã, giai đoạn và khi tăng chi phí. Đề xuất chỉ chuyển sang duyệt paper khi cận dưới 95% của lợi ích tăng thêm dương, toàn hệ thống lãi sau chi phí, không vi phạm trần rủi ro và vượt kỳ xác nhận đã khóa. Một nhánh lỗ ít hơn vẫn chưa đủ.
4. Dữ liệu sai hoặc thiếu liên kết thì `BLOCKED`. Thiếu quan sát thì `INSUFFICIENT_DATA`. Nếu kiểm định hợp lệ không đạt điều kiện đã đăng ký thì `NO_GO` cho phiên bản. Tắt quyền quyết định của mô-đun gây hại lặp lại hoặc không đủ bù chi phí, giữ lại nhật ký để đối chiếu. Không tự chuyển sang tiền thật.

## 6. Dữ liệu, kiểm thử và tài liệu bàn giao

- Khi dựng sổ lệnh từ luồng độ sâu, nếu `pu` khác `u` trước đó, đánh dấu mất đồng bộ và dựng lại từ ảnh chụp. Tạm ngừng dùng độ sâu đó cho cấp vốn. Lưu thời gian sàn, nhận, quyết định, khớp và số thứ tự. Nguồn [Binance về đồng bộ sổ lệnh](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/How-to-manage-a-local-order-book-correctly).
- Khoảng funding có thể thay đổi. Lưu lịch có hiệu lực theo hợp đồng và thời điểm thay đổi, tách lúc phát sinh với lúc nhận. Nguồn [Binance về funding](https://www.binance.com/en-IN/support/faq/detail/360033525031). Tham khảo [SQLite về WAL và giới hạn ghi](https://www.sqlite.org/wal.html) cho R8.
- [tests/conftest.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/ed0e112aa55ded4732148c10c68257091793d1d9/tests/conftest.py) có nhóm ca cũ tắt điều kiện cấp vốn về thông số hợp đồng và độ sâu để kiểm tra tương thích. Giữ các ca đó và thêm ca tương ứng có dữ liệu hợp lệ với chính sách mặc định. Mỗi báo cáo PR cần phân biệt đã có mã, kiểm thử thành công, dữ liệu thực đủ, và vượt kiểm định kinh tế.
- **Phạm vi đã kiểm tra.** Đọc mã và thay đổi ở mốc nêu trên. Chạy trực tiếp các hàm trên Python với dữ liệu nhân tạo, SQLite tạm và các hàm trợ giúp trích từ bài kiểm thử của repo. Môi trường thiếu `pytest`, `loguru` và `pandas_ta_classic`. Dùng logging chuẩn và thay phần nhập thư viện phân tích kỹ thuật không được gọi trong ca phát lại đã có sẵn tín hiệu. Chưa chạy toàn bộ pytest, huấn luyện hoặc backtest mới trên dữ liệu thị trường. Các điểm về luồng ngoại lệ, đóng gói mô hình và chính sách tương lai là nhận xét đọc mã hoặc đề xuất, không phải sự cố đã quan sát ở môi trường vận hành.

## Phụ lục · Mã tái hiện R1–R4 và R9

Chạy bằng Python từ thư mục gốc ở commit trên trong môi trường test đã cài phụ thuộc của repo. Mã chỉ dùng thư mục tạm. Đối chiếu đầu ra với bảng trong từng mục rồi chuyển thành kiểm thử hồi quy theo **kết quả cần đạt**. Kết quả cũ có lỗi chỉ dùng để xác minh đã tái hiện.

```python
import os
os.environ["SCANNER_SKIP_DOTENV"] = "1"

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd
from learning import _portfolio_reporting as report
from learning import account_ledger, opportunity_accounting
from learning._portfolio_equity import equity_state
from learning.probability_evaluation import rows_from_replay, summarize
from learning.risk_exposure import exposure
from learning.rule_portfolio import evaluate_rules, rule_weights
from learning.stress_loss import stress_state
from tests.test_p05_partial_quantity import NOW, _quote, _register, _tracker, _trade
from tests.test_p06c_funding_settlements import H, _hold, _publish
from tests.test_p9_portfolio_replay import quote, replay, setup

# R1. Cú sốc tại ngày 310. Cả ba nhánh dùng đúng một chuỗi giá.
day = 86_400_000
idx = 1_735_689_600_000 + np.arange(400) * day
p = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
p[310:] *= .60
close = pd.DataFrame({"A": p, "B": 100.0}, index=idx)
params = {"lookback": 20}
print("weights", rule_weights("tsmom", params, close, close * 0).iloc[309].to_dict())
for col in (None, "B", "A"):
    funding = close * 0
    if col is not None:
        funding.loc[idx[310], col] = np.nan
    result = evaluate_rules(close, funding, split_ms=int(idx[200]), bar_ms=day,
                            grid={"tsmom": [params]})
    test = result["families"]["tsmom"]["out_of_sample"]
    print("R1", col, result["verdict"], test["bars"], test["total_return_pct"])

# R2. Chênh lệch giữa dữ liệu biết tại thời điểm ra quyết định và số sau tất toán.
with TemporaryDirectory() as tmp:
    tr = _tracker(Path(tmp), 0.0)
    pt = tr.portfolio
    t = NOW + 21 * H
    with patch.object(report, "_now_ms", return_value=NOW + 20 * H):
        sym = _hold(tr, "LONG")
    before = report.snapshot(pt, now_ms=t)
    _publish(tr, sym, mark=101.0, rate=.001)
    with patch.object(report, "_now_ms", return_value=NOW + 27 * H):
        pt.sync()
    history = report.snapshot(pt, now_ms=t)
    final = report.snapshot(pt, now_ms=NOW + 28 * H)
    pos = _trade(tr)[1]
    with tr.store._connect() as conn:
        check = opportunity_accounting.reconcile_branch(conn, pt.account_id, [pos])
        known = account_ledger.balance(conn, pt.account_id, 100, as_of_ms=t, known_by_ms=t)
    print("R2", pos["net_pnl_usdt"], final["realized_pnl_usdt"],
          final["winning_positions"], check["account"]["ok"], check["ok"])
    print("at +21h", before["realized_balance_usdt"], history["realized_balance_usdt"], known)

# R3. Cùng một quyết định và báo giá. Chỉ đổi thứ tự hai bản ghi.
with TemporaryDirectory() as tmp:
    keep = dict(setup(), kind="opportunity", opportunity_id="X", candidate_id="kept",
                method="order_flow", status="accepted", ranking_features={"p_fill": .9})
    drop = dict(keep, candidate_id="dropped", method="sweep_reclaim",
                status="rejected", ranking_features={"p_fill": .1})
    for i, pair in enumerate(([drop, keep], [keep, drop])):
        events = pair + [quote(100, 1), quote(102, 2)]
        branch = replay(Path(tmp), events, name=f"run{i}")["branches"]["baseline"]
        rows = rows_from_replay(events, branch, probability_field="p_fill",
                                target="fill", phase="forward")["rows"]
        print("R3", branch["opportunity_accounting"]["opportunities"][0]["method"],
              branch["ledger"][0]["method"], rows[0]["realized_net"], summarize(rows)["brier"])

# R3b. So xếp hạng đơn thuần với nhu cầu cho phép đứng ngoài.
with TemporaryDirectory() as tmp:
    for i, scores in enumerate(({}, {"expected_incremental_usdt": -.25})):
        events = [dict(setup(), ranking_features=scores), quote(100, 10), quote(102, 20)]
        policy = dict(rank_by="expected_incremental_usdt", batch_window_ms=5, max_per_batch=1)
        branch = replay(Path(tmp), events, name=f"rank{i}", candidate=policy)["branches"]["candidate"]
        print("R3b", scores, branch["selection_policy"]["missing_scores"], branch["metrics"]["funded_fills"])

# R4. Rủi ro sau chốt một nửa. Đọc số đỉnh trước mọi lời gọi equity_state trực tiếp.
with TemporaryDirectory() as tmp:
    tr = _tracker(Path(tmp), .5)
    sym, direction, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, direction)
    _quote(tr, sym, plan.take_profit, 2, direction)
    pt = tr.portfolio
    t = NOW + 2000
    sql = "SELECT COUNT(*), MAX(equity_usdt) FROM paper_equity_peaks"
    with tr.store._connect() as conn:
        before = tuple(conn.execute(sql).fetchone())
        risk = exposure(pt, conn, t)
    with tr.store._connect() as conn:
        after = tuple(conn.execute(sql).fetchone())
        state = equity_state(pt, conn, t, prefer_live=True)
        print("R4", before, after, risk["sides"]["LONG"], state["reserved_margin_usdt"])
        # Đầu vào nhân tạo để cô lập công thức khi giá đã vượt stop.
        state["marks"][0]["mark_price"] = 98.0
        state["equity_usdt"] = 99.60
        shock = stress_state(pt, conn, t, state, stop_gap_bps=50)
        print("stress", shock["equity_usdt"], shock["all_stops_equity_usdt"])

# R9. Thời điểm hiệu lực và dữ liệu quy tắc hợp đồng.
from learning.capital_levels import basket_leg_check, compare_capital_levels
from tests.test_p9_portfolio_replay import contract

prices = {f"S{i}": 100.0 for i in range(20)}
valid = dict(quantity_step=.001, min_quantity=.001, min_notional=5, contract_size=1,
             source="fixture", as_of_ms=1000)
for item in [valid, dict(valid, as_of_ms=2000), {"quantity_step": .001}]:
    result = basket_leg_check(100, prices, dict.fromkeys(prices, item), as_of_ms=1000)
    print("R9", result["tradeable_legs"], result["minimum_capital_for_all_legs_usdt"])

with TemporaryDirectory() as tmp:
    events = [setup(), quote(100, 1), quote(102, 2)]
    events[0]["metadata"]["execution_rules"] = {"quantity_step": .001, "min_notional": 20}
    levels = compare_capital_levels(events, contract(events), [5, 50, 1000], output_directory=tmp)
    for row in levels["levels"]:
        print("level", row["capital_usdt"], row["funded_fills"], row["money_reconciled"])
```

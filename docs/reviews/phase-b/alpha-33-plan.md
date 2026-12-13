# Alpha.33 · Mô phỏng liên tục trên máy cá nhân

**Đề xuất ngày 13/12/2026** cho [main tại 0e57ba8](https://github.com/hhhhlalal/crypto-scanner-v4/commit/0e57ba8052fabcd28447ee3f1799890c4d6e07b3) sau [#181](https://github.com/hhhhlalal/crypto-scanner-v4/pull/181). Phiên bản trong [VERSION.txt](../../../VERSION.txt) vẫn là `4.0.0-alpha.32-p8-sizing-correctness`. Đây là kế hoạch trước khi triển khai. Chưa phát hành Alpha.33 hoặc chạy paper dài hạn.

**Mục tiêu của bản này** là trả lời một câu hỏi. Nếu máy chia dữ liệu thành nhiều tệp hoặc phải mở lại chương trình, bốn tài khoản mô phỏng có giữ đúng vị thế, tiền và rủi ro như khi chạy liền mạch không?

- **Có thể làm ngay** bằng dữ liệu kiểm thử trên máy phát triển. Hai agent bắt đầu song song ở 33.1 và 33.2. Chốt định dạng phiên trước khi làm 33.3 và 33.4.
- **Đích nghiệm thu trên máy cá nhân** là một phiên BTC/USDT và ETH/USDT có đủ 60 phút dữ liệu công khai, phát lại ở 2, 10, 50 và 100 USDT, kiểm tra được từng lần khớp và khôi phục được từng sổ. Máy chỉ cần thức và có mạng trong thời gian đo. Chưa cần thuê VPS.
- **Điểm dừng** là báo cáo kỹ thuật và quyết định có đủ điều kiện thử 6 giờ hay chưa. Dịch vụ paper chính thức dùng một tài khoản. Bốn mức vốn được so sánh bằng cách phát lại cùng một nguồn dữ liệu, tách khỏi dịch vụ. Không tự khởi chạy dịch vụ, đổi chiến lược hoặc bật tiền thật.

## 1. Vì sao cần làm trước khi chạy dài

[Agent 1 và Dot](01-market-data-preflight.md) ghi nhận 0 báo giá trong các lô công khai đã thử. Chưa kiểm tra kết nối trên máy cá nhân của Thái. Kế hoạch lấy Windows làm môi trường thử đầu tiên. [#181](https://github.com/hhhhlalal/crypto-scanner-v4/pull/181) đã sửa đường WebSocket của bước kiểm tra để khớp trình thu. Giữ thay đổi đó.

Agent 2 đã kiểm tra độc lập trên Linux, Python 3.12.16, CCXT 4.5.97 tại `0e57ba8`. Nhóm kiểm thử liên quan đạt 54/54 và ba bộ kiểm toán đạt 13/13, 112/112, 65/65. Các ca bổ sung sau đây đều dùng dữ liệu giả lập và SQLite tạm.

### Một ví dụ làm thay đổi kết luận về vốn

Dùng tám sự kiện có sẵn trong [bài kiểm thử hiệu quả vốn](../../../tests/test_a1_capital_efficiency.py), gồm một lệnh LONG và một lệnh SHORT. Chia ngay sau hai lần chốt một phần. Từng lần gọi [replay_batch](../../../deploy/phase-b/capital_levels.py) hiện cho kết quả sau ở nhánh `baseline` với vốn 100 USDT.

| Đầu vào | Vị thế cuối lượt | Số dư đã ghi nhận (USDT) | `reconciled` |
|---|---|---:|---|
| Cả 8 sự kiện | Đã đóng cả 2 | 103,699578 | true |
| 6 sự kiện đầu | Còn mở cả 2 | 99,956200 | true |
| 2 sự kiện cuối chạy thành lô riêng | Sổ mới, không có vị thế nào để đóng | 100,000000 | true |

Đối soát từng lô chỉ kiểm tra sổ của chính lô đó. Nếu gọi đây là một phiên, hai lần đóng vị thế bị bỏ sót. **Cấm cộng PnL, drawdown hay vốn chiếm dụng của các lô khởi tạo lại.** Các số trên chỉ để tái hiện lỗi, không dùng dự báo lợi nhuận.

### Các trường hợp cần chặn

| Bằng chứng tại mốc kiểm tra | Yêu cầu cho Alpha.33 |
|---|---|
| Từ gốc repo, bỏ `PYTHONPATH` và đưa vào một lô giả lập đạt. Lệnh `python deploy/phase-b/capital_levels.py` lỗi `ModuleNotFoundError: learning` khi bắt đầu replay. Chạy dạng module thì vào được luồng xử lý. | Kiểm thử đúng lệnh người dùng sẽ chạy trong tiến trình sạch trên cả Windows và Linux. |
| Một lô đạt và một lô cách ly. `python -m deploy.phase-b.capital_levels` trả 0, `replayed=1` và `all_reconciled=true`. [Bài kiểm thử hiện có](../../../tests/test_a1_phase_b_kit.py) cho phép hành vi này khi xem riêng từng lô. | Giữ khả năng chẩn đoán từng lô. Quyết định đạt cho cả phiên phải xét đầy đủ danh sách đầu vào. |
| Giả lập tiến trình thu hoặc kiểm tra trả mã 1 nhưng JSON vẫn ghi `replay_input_only`. [capture_hour.py](../../../deploy/phase-b/capture_hour.py) vẫn trả 0. Giả lập gián đoạn 4 giây cũng chỉ ghi vào `gaps.jsonl`. | Kiểm tra đồng thời mã thoát, nội dung, tính đầy đủ và lịch sử kết nối. Ghi khoảng trống thật và chặn xác nhận liên tục. |
| Đưa đường dẫn sổ bị thiếu vào [branch_efficiency](../../../learning/capital_efficiency.py) với hai giao dịch. `restart.checked=false`, lý do `missing_branch_database`, nhưng `reconciliation.ok=true`. | Yêu cầu mở được đúng sổ, kể cả phiên không khớp lệnh. Phân biệt phiên không có giao dịch với phiên mất sổ. |
| Trong lô giả lập có báo giá nhưng không có giao dịch, báo cáo tóm tắt ghi đã đối soát. Báo cáo chi tiết vẫn có `unsealed_cohort` và `eligible_for_economic_evidence=false`. Hai chính sách mặc định cùng là `{}`. | Hiện rõ các lý do chặn ở báo cáo tổng. Hai chính sách giống nhau là phép kiểm tra tính lặp lại, chưa phải thử nghiệm thuật toán. |

## 2. Việc của hai agent

Mỗi dòng là một đầu việc có thể duyệt riêng. Ưu tiên sửa đường chạy và phép đối soát trước khi mở rộng thời lượng. Tách PR khi một dòng cần nhiều thay đổi độc lập.

| Mã | Chủ trì và phạm vi | Điều kiện hoàn thành |
|---|---|---|
| **33.1 · P0** | **Agent 1** phụ trách `deploy/phase-b/`, kiểm thử CLI và hướng dẫn Windows. | Một lệnh kiểm tra từ checkout sạch, thư mục mới, không cần đặt `PYTHONPATH`. Thiếu lô, lô rỗng, cách ly, JSON hỏng, mã thoát lỗi hoặc thiếu mã giao dịch đều chặn chế độ xác nhận phiên. Chế độ chẩn đoán ghi rõ số lô đã bỏ qua. |
| **33.2 · P0** | **Agent 2** phụ trách `learning/capital_efficiency.py`, đối soát và kiểm thử độc lập. | Sổ thiếu, sai tài khoản, thiếu bút toán, sai kết quả sau mở lại hoặc chưa kiểm tra đều không đạt. Phiên thật sự không khớp lệnh phải kiểm tra được số dư gốc và 0 bút toán giao dịch. Báo riêng chất lượng dữ liệu, tiền và điều kiện đánh giá kinh tế. |
| **33.3 · P1** | **Agent 1** phụ trách `ops/research_capture.py`, `ops/capture_quality.py` và bộ ghi phiên. Chờ thống nhất định dạng ở mục 3. | Giữ một kết nối thu qua các lần đổi tệp, có lịch quan sát độc lập với kích thước tệp, theo dõi từng mã. Mất mạng, máy ngủ, tràn hàng đợi, hết đĩa hoặc tiến trình chết phải để lại dấu vết. |
| **33.4 · P1** | **Agent 2** phụ trách `learning/economic_portfolio.py` và bộ phát lại nhiều phần. Phát triển từ mẫu chung ở mục 3. | Cùng chuỗi sự kiện cho kết quả giống nhau khi chạy liền, chia tệp và mở lại. Xử lý theo luồng, có điểm khôi phục, không nạp toàn bộ phiên dài vào RAM. Không đổi thuật toán khớp, quy tắc vốn hay phí. |
| **33.5 · Tích hợp** | **Agent 1** nối lệnh chạy và báo cáo. **Agent 2** dựng lại từ đầu ở tiến trình khác, đối chiếu tiền và thời gian. Bắt đầu sau khi 33.1–33.4 đã vào main. | Đạt ma trận mục 4. Sau đó mới kiểm tra nguồn công khai trên máy đủ điều kiện. Ghi rõ phần chưa chạy nếu thiếu máy hoặc thiếu kết nối. |

**Bàn giao** theo [sổ trao đổi](../agent-trao-doi.md#nghiệm-thu-từng-pr). Agent 1 giữ giao diện dòng lệnh và tài liệu sử dụng. Agent 2 giữ logic tiền và bộ đối chiếu độc lập. Dùng tệp kiểm thử riêng. Mỗi bên mở Draft PR trực tiếp vào main, gửi SHA, lệnh tái hiện, kết quả trước và sau, CI, giới hạn và cách quay lui. Bên còn lại kiểm tra trên SHA mới nhất bằng cả ca đúng lẫn ca sai. Thái quyết định gộp.

## 3. Thiết kế tối thiểu cần thống nhất

**Một phiên có thể ghi nhiều tệp.** [Bộ thu hiện tại](../../../ops/research_capture.py) mở phiên riêng cho từng lần gọi, giới hạn mặc định 50.000 sự kiện và quan sát thị trường một lượt. [Bộ kiểm tra hiện tại](../../../ops/capture_quality.py) cũng chỉ nhận một nhóm ứng viên cho mỗi mã. Chạy sáu tiến trình nối tiếp vẫn là sáu lô chẩn đoán.

1. **Ghi dữ liệu.** Agent 1 bàn giao một mẫu phiên hợp lệ và một mẫu bị ngắt. Mỗi phiên khóa trước mã phiên, SHA, mã băm cấu hình, chi phí, phiên bản xử lý, danh sách mã, lịch quan sát và giới hạn thời gian. Mỗi phần có số thứ tự, vị trí sự kiện đầu/cuối, thời điểm sàn và thời điểm nhận, mã băm nội dung, liên kết tới phần trước và lý do kết thúc. Kết thúc bất thường phải phát hiện được ngay cả khi tiến trình chưa kịp ghi lỗi.
2. **Kiểm tra dữ liệu.** Đánh phiên bản mới cho định dạng nhiều lượt quan sát. Đọc được dữ liệu cũ ở chế độ chẩn đoán. Kiểm tra từng nhóm ứng viên theo mã và lần quan sát, kể cả khi báo giá theo sau nằm ở tệp kế tiếp. Đo thời gian mất kết nối tách biệt với khoảng cách giữa hai báo giá. Không suy ra mất gói chỉ từ bước nhảy `update_id`. Không sắp xếp lại dữ liệu để chữa lỗi.
3. **Phát lại.** Agent 2 đọc các phần hợp lệ đúng thứ tự nhận, giữ thứ tự gốc khi trùng mili giây. Bảo toàn cấu hình nguồn. Mỗi biến thể ghi mã băm nguồn và thay đổi duy nhất là số dư đầu kỳ. Tạo bản ghi dẫn xuất có thể kiểm chứng, không gắn bản ghi gốc cho cấu hình vốn đã thay đổi. Giữ nguyên kiểm tra toàn vẹn của [replay_portfolios](../../../learning/economic_portfolio.py).
4. **Giữ trạng thái.** Mỗi tổ hợp vốn, nhánh và kịch bản chi phí có sổ riêng. Bốn mức vốn × hai nhánh tạo tám sổ cơ sở. Nếu chạy cả hai kịch bản tăng chi phí 6 và 12 điểm cơ bản, tổng cộng là 24 sổ. Có thể chạy tuần tự trên máy cá nhân. Mỗi sổ giữ vị thế, phần đã chốt, ký quỹ, phí dự phòng, đỉnh vốn, giới hạn rủi ro, funding còn chờ, hàng đợi tín hiệu và vị trí sự kiện đã ghi bền vững.
5. **Khôi phục.** Đảm bảo ghi tiền và vị trí đọc nhất quán. Khi mở lại, không được bỏ sót hoặc ghi hai lần cùng một sự kiện. Đối chiếu với phát lại từ đầu vào thư mục mới. Dừng phát lại ngay khi sai danh tính hoặc sai tiền. Chỉ cho phép nối tiếp phiên nếu toàn bộ dữ liệu nguồn còn nguyên vẹn. Nếu mất dữ liệu lúc thu, phải ghi khoảng trống và tách phiên.

## 4. Ma trận nghiệm thu

| Tình huống | Bằng chứng cần có |
|---|---|
| Chạy liền, chia sau từng sự kiện, chia giữa hai lần chốt, dừng tiến trình trước và sau ghi sổ | Khớp danh tính, số lần khớp, vị thế, bút toán, thứ tự quyết định, đỉnh vốn và trạng thái rủi ro. Sai lệch tiền tối đa 0,000001 USDT cho từng sổ và từng lệnh. |
| Mức 2 USDT bị từ chối theo quy tắc của mẫu và mức 100 USDT khớp cả hai chiều | Giữ đúng cơ hội, lý do từ chối và kết quả đối chứng. Không tăng đòn bẩy hoặc hạ giới hạn để tạo lệnh. |
| Thiếu tệp giữa, trùng tệp, sửa nội dung, đổi cấu hình, sai thời gian, mất một mã, có lô cách ly | Không xuất kết quả toàn phiên. Ghi phần lỗi và thời gian ảnh hưởng. Lô đạt vẫn có thể kiểm tra riêng. |
| Funding đến trễ, lặp, mâu thuẫn, thiếu giá đánh dấu hoặc còn vị thế mở | Tách ước tính, đã quyết toán và chưa xác minh. Không tự điền 0. Bút toán bù chỉ xuất hiện một lần. Giữ nguyên lý do chặn đánh giá kinh tế. |
| Máy Windows sạch, đường dẫn có dấu hoặc khoảng trắng, đã có scanner, tắt terminal, sleep rồi mở máy | Kiểm tra PID và đường dẫn thực, từ chối ghi đè, đóng kết nối SQLite trước khi dọn tệp tạm. Báo được trạng thái, tiến độ và lý do dừng. Kiểm tra môi trường không tự gọi `Start`. |
| Tải 1.000, 10.000 và 100.000 sự kiện | Đo tốc độ, độ trễ p50/p95/p99, RAM đỉnh, dung lượng và thời gian khôi phục trên cùng máy. So mã băm trạng thái. Dùng tốc độ và dung lượng thực đo để quyết định khả năng chạy lâu. |

Các kiểm thử gốc cần chạy lại từ thư mục repo, bổ sung kiểm thử của từng PR và CI Linux/Windows. Giữ cấu hình cách ly trong [hướng dẫn chạy](reproduce-on-host.md). Không dùng dữ liệu vận hành.

~~~bash
python -m pytest -q tests/test_a1_phase_b_kit.py tests/test_a1_capital_efficiency.py tests/test_a2_capture_quality.py tests/test_research_capture.py
python -m tests.a2_a1_acceptance
python -m tests.a2_phase_a_audit
python -m tests.a2_money_audit
~~~

<details>
<summary>Tái hiện bảng tám sự kiện trên 0e57ba8 bằng Python tại gốc repo</summary>

~~~python
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.test_a1_phase_b_kit import _load, eff, p, freeze_cohort

kit = _load("capital_levels")
events = eff._events()
with TemporaryDirectory() as tmp:
    for name, rows in [("full", events), ("head", events[:6]), ("tail", events[6:])]:
        path = Path(tmp) / name
        freeze_cohort(rows, p.contract(rows), path / "cohort")
        report = kit.replay_batch(path / "cohort", path / "result")
        level = next(x for x in report["levels"] if x["capital_usdt"] == 100)
        branch = level["branches"]["baseline"]
        print(name, branch["available"]["final_realized_balance_usdt"],
              report["reconciled"], branch["reconciliation"]["restart"])
~~~

</details>

## 5. Khi nào chuyển bước

| Mốc | Điều kiện để đi tiếp | Khi chưa đạt |
|---|---|---|
| Ngoại tuyến | Hoàn thành 33.1–33.5 phần kiểm thử, duyệt chéo và CI. | Sửa ca lỗi trên dữ liệu giả lập. Không cần đợi máy nhận được Binance. |
| Máy cá nhân, 60 giây | [Kiểm tra môi trường](../../../deploy/phase-b/check_env.py) và ba bộ kiểm toán đạt. Cả BTC và ETH có báo giá hợp lệ sau quan sát. Thu và kiểm tra đều trả 0, `status=replay_input_only`. | Giữ bằng chứng gốc, báo nguyên nhân. Không đi vòng giới hạn truy cập. |
| Máy cá nhân, 60 phút | Một phiên đủ thời lượng, không mất đoạn, sổ khớp sau khôi phục. Báo số phút thực, số báo giá, cơ hội, từ chối, lệnh và chi phí theo từng mức vốn. | Nếu chỉ có phiên ngắn thì báo riêng từng phiên. Có thể đạt kiểm tra kết nối với 0 lệnh, vẫn thiếu dữ liệu để so chiến lược. |
| Sau Alpha.33 | Thái xem kết quả, quyết định thử paper 6 giờ, sau đó 24 rồi 72 giờ nếu máy duy trì được. Chỉ tính từ lúc xác nhận scanner, báo giá và sổ cùng tiến triển. | Hủy xác nhận thời lượng liên tục khi mất dữ liệu. Nếu lệch tiền, dừng cấp vốn mô phỏng, giữ nguyên SQLite, WAL và log. |

**Quay lui.** Giữ đường chẩn đoán theo lô cũ. Nếu phiên mới có lỗi, dừng ở phần đã niêm phong, giữ nguyên dữ liệu, quay về phiên bản trước ở thư mục khác. Không ghi đè sổ cũ hay lấy kết quả chẩn đoán thay báo cáo toàn phiên.

**Máy chỉ chạy được vài giờ mỗi ngày.** Dùng các phiên riêng để đo độ ổn định, dung lượng và chất lượng báo giá theo khung giờ. Báo cả thời gian bỏ trống. Không coi lúc máy tắt là thời gian không có giao dịch. Chỉ cân nhắc máy luôn bật khi cần kiểm chứng qua đêm và kết quả thử ngắn đã đạt.

## 6. Hướng thuật toán sau khi đo được tiền

Ưu tiên tiếp theo là xác định hao hụt ở đâu trước khi thêm tín hiệu. Từ cùng tập cơ hội, báo số ứng viên, số đủ quy tắc, số được cấp vốn, số khớp, số đóng và kết quả sau phí, spread, trượt giá cùng funding. Tách theo mã, chiều và mức vốn. Nếu vốn nhỏ thường bị từ chối vì giá trị tối thiểu, báo tỷ lệ và nguyên nhân thay vì thay đổi giới hạn.

Đợt tiếp theo cần bổ sung bằng chứng về giá đánh dấu và quyết toán funding cho từng kỳ đủ điều kiện. Khi dữ liệu đạt, đăng ký trước một giả thuyết về **lọc chi phí thực hiện** cho nhánh scalp theo [kế hoạch thí nghiệm A4](../agent-trao-doi.md#đợt-c-và-d). Giữ nguyên lịch ưu tiên của các thí nghiệm khác. So với nhánh hiện tại trên cùng cơ hội, vốn, giới hạn và thời điểm. Khóa quy tắc, ngân sách thử, tập ngoài mẫu, mức cải thiện tối thiểu và quy tắc dừng trước khi xem kết quả.

Báo chênh lệch USDT ròng theo ngày kể cả ngày đứng ngoài, sụt giảm vốn, ngày xấu nhất, khoảng tin cậy theo khối ngày và kết quả khi tăng chi phí. Giữ toàn bộ lần thử thất bại. Chưa đủ mẫu thì ghi `INSUFFICIENT_DATA`. Sai phép đo thì ghi `BLOCKED`. Không qua tiêu chí đã khóa thì ghi `NO_GO`. Cả mốc 72 giờ lẫn CI xanh đều không tự cấp quyền giao dịch thật.

**Giới hạn xuyên suốt** theo [AGENTS.md](../../../AGENTS.md). Chỉ paper và replay, không khóa API, không dữ liệu production, không DCA, không đổi giới hạn rủi ro, không tự huấn luyện hay thăng hạng mô hình. R3 tiếp tục tạm hoãn.

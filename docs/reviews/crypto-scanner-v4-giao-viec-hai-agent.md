# Crypto Scanner V4 · Giao việc cho hai agent sau PR #116

**Mốc kiểm tra ngày 12/12/2026** · [hhhhlalal/crypto-scanner-v4](https://github.com/hhhhlalal/crypto-scanner-v4) · [`97907b0`](https://github.com/hhhhlalal/crypto-scanner-v4/commit/97907b0910849f0d57e9fc65f04ded6ae722e01b)

## Cách dùng cho Thái

Đính kèm cùng tệp này cho hai phiên agent đã kết nối với repo và có quyền tạo nhánh, mở PR. Trong mỗi phiên, dán đúng một lệnh bên dưới. Nếu chỉ có một agent, giao R1a trước, R4a sau. Hai mã này là cách chia nhỏ R1 và R4 của bản rà soát sau #115.

**Gửi Agent 1**

> Bạn là Agent 1. Đọc quy ước chung và mục R4a trong tệp đính kèm. Triển khai ngay R4a trên nhánh riêng từ main mới nhất. Chứng minh việc đọc báo cáo không thể ghi đỉnh vốn và việc xử lý sự kiện trong mô phỏng vẫn cập nhật đúng đỉnh vốn. Chạy kiểm thử, mở PR nháp vào main, theo dõi CI và báo theo mẫu. Chỉ làm R4a lần này. Không tự merge.

**Gửi Agent 2**

> Bạn là Agent 2. Đọc quy ước chung và mục R1a trong tệp đính kèm. Triển khai ngay R1a trên nhánh riêng từ main mới nhất. Chứng minh ngày lỗ được giữ nguyên khi mã không có vị thế thiếu funding. Khi thiếu funding cần để tính lãi lỗ, chặn kết luận GO. Tận dụng phần đã có ở #116. Chạy kiểm thử, mở PR nháp vào main, theo dõi CI và báo theo mẫu. Chỉ làm R1a lần này. Không tự merge.

## Quy ước chung cho agent

1. Đọc [AGENTS.md](https://github.com/hhhhlalal/crypto-scanner-v4/blob/main/AGENTS.md), [phân công hiện tại](https://github.com/hhhhlalal/crypto-scanner-v4/blob/main/docs/reviews/phan-chia-cong-viec.md) và [kế hoạch gốc](https://github.com/hhhhlalal/crypto-scanner-v4/blob/main/docs/reviews/crypto-scanner-v4-ke-hoach-nang-cap.md). Kiểm tra main mới nhất, PR đang mở, nhánh hiện tại và thay đổi chưa lưu. Nếu có công việc đang làm dở, bảo toàn thay đổi và tách nhánh hoặc worktree. Nếu nguyên nhân đã được sửa, chỉ ra commit và kiểm thử chứng minh, tránh viết lại.
2. Trước khi sửa, nêu ngắn gọn SHA gốc, tệp dự kiến sửa và ca cần tái hiện. Tiếp tục thực hiện ngay trong phạm vi đã giao. Dùng dữ liệu tạm. Giữ giao dịch mô phỏng, một lần vào lệnh, không DCA, không đổi giới hạn rủi ro, không dùng khóa hoặc cơ sở dữ liệu thật, không tự kích hoạt mô hình.
3. Chạy ca hồi quy trên mã gốc, lưu lỗi và số đo. Sửa nguyên nhân rồi chạy lại chính ca đó, bổ sung ít nhất một ca biên độc lập. Giữ các kiểm thử cũ. Không sửa ngưỡng, bỏ ca lỗi, vô hiệu hóa kiểm tra, lọc dữ liệu bất lợi hay gắn cứng kết quả cho ví dụ.
4. Mỗi nhánh một mục tiêu, mỗi PR nhắm thẳng vào `main`. Nếu cần sửa tệp do bên kia phụ trách, thực hiện quy ước ghi chú trong tài liệu phân công trước khi sửa. Tách PR ghi chú theo quy định repo. Không xếp PR của mình lên nhánh bên kia.
5. Kiểm tra lại main trước khi mở PR nháp. Chạy nhóm kiểm thử liên quan và bộ đầy đủ nếu môi trường đáp ứng. Theo dõi CI Linux và Windows, sửa lỗi thuộc phạm vi. Ghi rõ phần chưa chạy hoặc còn chờ. Không tự merge, không đẩy trực tiếp lên main. Nếu thiếu quyền tạo PR, giao bản thay đổi, lệnh đã chạy và lý do.

## Agent 1 · R4a · Tách đọc báo cáo khỏi ghi đỉnh vốn

**Nhánh gợi ý** `fix/a1-r4a-read-only-exposure`

Bắt đầu ở [risk_exposure.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/97907b0910849f0d57e9fc65f04ded6ae722e01b/learning/risk_exposure.py#L37) và [_portfolio_equity.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/97907b0910849f0d57e9fc65f04ded6ae722e01b/learning/_portfolio_equity.py#L216). Kiểm tra các nơi gọi `equity_state`. Phạm vi ưu tiên gồm hai tệp này và `tests/test_r4a_read_only_exposure.py`. Đợt sau xử lý ký quỹ còn lại và công thức stress.

**Vấn đề đã tái hiện.** Sau chốt một nửa, chỉ gọi `exposure()` đã làm số dòng đỉnh tăng từ 0 lên 1, đỉnh tài khoản từ 100 lên 100,069. Khi bật `query_only` ngay từ lần đọc đầu, SQLite từ chối thao tác ghi.

**Nghiệm thu**

- [ ] Đọc lần đầu trên kết nối chỉ đọc vẫn trả đúng trạng thái. Đọc lặp lại không ghi dữ liệu. Không bắt rồi bỏ qua lỗi SQLite.
- [ ] Với cùng một chuỗi sự kiện, chạy ba cách gồm không xem, xem một lần và xem sau mỗi bước. Sổ tiền, đỉnh, cầu dao và quyết định vào lệnh phải trùng nhau tại cùng mốc. Thử thêm khởi động lại.
- [ ] Ca đối chứng dương phải chứng minh khi vốn thật sự tăng do sự kiện trong mô phỏng, đường xử lý sự kiện vẫn cập nhật đỉnh. Không xóa toàn bộ logic ghi đỉnh để làm kiểm thử qua.
- [ ] Chạy lại các ca rủi ro #109 và #113. Ghi rõ nơi duy nhất chịu trách nhiệm cập nhật đỉnh hoặc giải thích trường hợp cần nhiều nơi.

**Hai ca khởi đầu cho `tests/test_r4a_read_only_exposure.py`**

```python
from learning.risk_exposure import exposure
from tests.test_p05_partial_quantity import NOW, _quote, _register, _tracker


def partial_book(tmp_path):
    tr = _tracker(tmp_path, .5)
    sym, direction, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, direction)
    _quote(tr, sym, plan.take_profit, 2, direction)
    return tr


def test_exposure_works_on_read_only_connection(tmp_path):
    tr = partial_book(tmp_path)
    with tr.store._connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        risk = exposure(tr.portfolio, conn, NOW + 2000)
        assert risk["open_positions"] == 1


def test_reading_exposure_never_persists_a_peak(tmp_path):
    tr = partial_book(tmp_path)

    def peaks():
        with tr.store._connect() as conn:
            rows = conn.execute("SELECT * FROM paper_equity_peaks ORDER BY rowid")
            peak = conn.execute("SELECT equity_high_water_mark_usdt FROM paper_accounts")
            return [tuple(r) for r in rows], [tuple(r) for r in peak]

    before = peaks()
    with tr.store._connect() as conn:
        exposure(tr.portfolio, conn, NOW + 2000)
    after = peaks()
    assert before == after, (before, after)
```

```bash
python -m pytest -q tests/test_r4a_read_only_exposure.py tests/test_p13a_stress_loss_gate.py tests/test_p13b_risk_recovery.py
```

## Agent 2 · R1a · Không mất ngày lỗ khi thiếu funding

**Nhánh gợi ý** `fix/a2-r1a-funding-coverage`

Bắt đầu ở [rule_portfolio.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/97907b0910849f0d57e9fc65f04ded6ae722e01b/learning/rule_portfolio.py#L156) và [trend_research.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/97907b0910849f0d57e9fc65f04ded6ae722e01b/learning/trend_research.py#L394). Phạm vi ưu tiên gồm hai tệp này và `tests/test_r1a_funding_coverage.py`. [PR #116](https://github.com/hhhhlalal/crypto-scanner-v4/pull/116) đã thêm lịch theo hợp đồng và phát hiện mâu thuẫn. [Phần còn thiếu](https://github.com/hhhhlalal/crypto-scanner-v4/blob/97907b0910849f0d57e9fc65f04ded6ae722e01b/docs/PAPER_FILLS.md#L115) gồm nối lịch vào `load_panel`. Tách việc nối lịch đầy đủ thành R1b nếu cần, giữ R1a tập trung ở cách mô phỏng và đánh giá dữ liệu thiếu.

**Vấn đề đã tái hiện.** Cùng chuỗi giá ngoài mẫu, tại thời điểm trước cú sốc tỷ trọng A bằng 0,5 và B bằng 0. Dữ liệu đủ cho 199 kỳ, −14,1759%, `NO_GO`. Chỉ xóa một ô funding ở B hoặc A đều cho 198 kỳ, +7,1452%, `GO`. Đây là ví dụ nhân tạo để bắt lỗi đo lường.

**Nghiệm thu**

- [ ] Khi B không có vị thế và tín hiệu không dùng funding của B, thiếu funding tại B phải giữ nguyên ngày, chi phí, chuỗi lãi lỗ và kết luận so với đối chứng. So sánh cả chỉ mục thời gian.
- [ ] Thiếu ở A đang giữ thì vẫn phản ánh biến động giá và phí đã biết, ghi rõ kỳ chờ cùng lý do và chặn `GO` cho kết quả liên quan. Nếu ảnh hưởng dữ liệu chọn tham số, ngăn chọn ứng viên từ mẫu bị cắt. Không thay nghĩa vụ chưa biết bằng 0.
- [ ] Tách funding làm tín hiệu của chiến lược carry khỏi funding thanh toán. Thử thêm SHORT, thời điểm đổi vị thế, funding 0 hợp lệ, nhiều mã và dữ liệu mâu thuẫn. Kiểm tra cả nơi dùng chung hàm `simulate` trong trend.
- [ ] Phân biệt hàng cuối vốn chưa có kỳ tiếp theo với kỳ dự kiến nhưng thiếu dữ liệu. Thêm kiểm tra dương để chiến lược đủ bằng chứng hợp lệ vẫn có thể qua cổng.

**Hai ca khởi đầu cho `tests/test_r1a_funding_coverage.py`**

```python
import numpy as np
import pandas as pd

from learning.rule_portfolio import evaluate_rules, rule_weights


def run_tsmom(missing=None):
    day = 86_400_000
    idx = 1_735_689_600_000 + np.arange(400) * day
    price = 100 * np.exp(np.cumsum(np.random.default_rng(42).normal(.001, .002, 400)))
    price[310:] *= .60
    close = pd.DataFrame({"A": price, "B": 100.0}, index=idx)
    funding = close * 0
    params = {"lookback": 20}
    if missing is not None:
        funding.loc[idx[310], missing] = np.nan
    w = rule_weights("tsmom", params, close, funding).iloc[309]
    assert w["A"] > 0 and w["B"] == 0
    out = evaluate_rules(close, funding, split_ms=int(idx[200]), bar_ms=day,
                         grid={"tsmom": [params]})
    return out["verdict"], out["families"]["tsmom"]["out_of_sample"]


def test_flat_coin_missing_funding_keeps_loss():
    reference, complete = run_tsmom()
    verdict, actual = run_tsmom("B")
    assert reference == "NO_GO" and complete["bars"] == 199
    assert actual["bars"] == complete["bars"], (actual["bars"], complete["bars"])
    assert np.isclose(actual["total_return_pct"], complete["total_return_pct"],
                      atol=1e-9, rtol=0)
    assert verdict == reference


def test_held_coin_unknown_funding_blocks_go():
    verdict, actual = run_tsmom("A")
    assert verdict != "GO", (verdict, actual.get("bars"))
```

Ca thứ hai mới kiểm tra chặn `GO`. Bổ sung kiểm tra trạng thái chờ, ngày thiếu và phần lãi lỗ đã biết theo giao diện sau sửa.

```bash
python -m pytest -q tests/test_r1a_funding_coverage.py tests/test_rule_portfolio.py tests/test_trend_research.py tests/test_p02_selection_cutoff.py tests/test_p03_fillable_prices.py tests/test_p04_funding_complete.py tests/test_a2_funding_schedule.py
```

## Kiểm tra chéo trước khi gộp

Khi có PR nháp và SHA, gửi lệnh này cùng đường dẫn PR và SHA cho agent còn lại. Giữ nguyên nhánh đang làm, dùng worktree tách riêng nếu cần.

> Đọc PR của agent kia tại đúng SHA đang xét, chỉ nhận xét và chạy kiểm thử độc lập. Tìm một ca mà bản sửa có thể vượt kiểm thử nhưng vẫn sai. Với R4a, kiểm tra trường hợp vô tình tắt luôn cập nhật đỉnh. Với R1a, kiểm tra trường hợp đổi mọi kết quả thành NO_GO hoặc coi funding chưa biết là 0. Báo tệp, hàm, đầu vào, mong đợi, thực tế và mức độ. Không sửa nhánh của tác giả. Kết luận sẵn sàng gộp, cần sửa hoặc chưa đủ bằng chứng.

**Mẫu trả kết quả cho mỗi PR**

| Nội dung | Ghi cụ thể |
|---|---|
| Nhận dạng | Mã việc, SHA main gốc, SHA đã kiểm tra, liên kết PR nháp |
| Nguyên nhân | Tệp, hàm, lý do sai và tác động |
| Bằng chứng | Trước sửa, sau sửa và kết quả mong đợi trên cùng dữ liệu |
| Kiểm thử | Lệnh đã chạy, số đạt, lỗi, bỏ qua, CI Linux và Windows cùng SHA |
| Phạm vi | Tệp thay đổi, ảnh hưởng tới báo cáo cũ, việc còn lại, cách quay lui |

Chỉ xem xét gộp khi các ca nghiệm thu đạt, CI hai nền tảng xanh, đã xem nhận xét chéo và không còn lỗi chặn. Sau khi gộp cả hai, chạy lại hai nhóm trên cùng main. Nếu mục sau phụ thuộc mục trước, tạo nhánh từ main đã gộp.

## Hàng đợi tiếp theo

Khi nhận lệnh cho đợt tiếp theo, xử lý từng mục theo PR riêng. Giữ các việc đã có trong kế hoạch gốc, tránh lặp lại phần đã hoàn thành.

| Đợt | Agent 1 | Agent 2 | Điều kiện chuyển tiếp |
|---|---|---|---|
| 2 | R4b. Tách PR ký quỹ sau chốt khỏi PR tính stress. Ký quỹ 2,2 phải còn 1,1 khi nhả một nửa. Giá xuyên stop không được làm tăng vốn giả định | R1b. Nối lịch funding, giá cuối bị thiếu, tất toán hủy niêm yết và kiểm tra thêm dữ liệu tương lai không đổi quyết định cũ | Thử cả LONG và SHORT. Không xóa kỳ chưa biết |
| 3 | R3. Gắn dự báo đúng ứng viên. Đảo thứ tự vẫn cùng quyết định phải giữ Brier 0,01 trong ca ứng viên thắng có xác suất 0,9. Đo độ phủ xếp hạng | R2. Phí từng lần khớp, funding đến trễ và kết quả theo lệnh. Tách số biết tại thời điểm quyết định khỏi số sau điều chỉnh | Agent 2 công bố giao diện đọc sổ. Agent 1 dùng giao diện này để kiểm tra hai nhánh replay sau khi R2 lên main |
| 4 | R7. Kiểm tra mã băm mô hình, hiệu chuẩn và mã tính tiền trước khi cho thay phiên bản | R5. Chặn nến tương lai tại đăng ký và kiểm tra lỗi swing trong HYBRID | Tiếp tục thu dữ liệu paper. Chưa tự thay mô hình |
| 5 | R6, R9, R8 thành các PR riêng cho vốn theo thời gian, tính hợp lệ của mức vốn và hiệu năng | Đối soát paper với backtest theo kỳ, cung cấp dữ liệu quy tắc hợp đồng cho R9 | Đo giá trị kinh tế sau khi các lỗi chặn đã xử lý |

**Giao diện chung của R2.** Agent 2 phụ trách sổ gốc và thời gian biết dữ liệu. Agent 1 phụ trách `economic_portfolio.py` và `opportunity_accounting.py`. Thống nhất mã tài khoản, mã lệnh, mốc phát sinh, mốc biết thông tin, khoản tiền có dấu, trạng thái và lý do chờ. Kiểm tra ca lãi tạm +0,087493 USDT đổi thành lỗ −0,023708 USDT sau tất toán, truy vấn theo dữ liệu biết ở giờ 21 phải giữ nguyên. Phát lại hai lần không cộng tiền trùng.

**Giới hạn xác minh.** Bốn hàm kiểm thử khởi đầu trên đã được gọi riêng trên bản sao mã tại mốc ghi đầu tệp, dùng dữ liệu giả lập, SQLite tạm và hàm trợ giúp của repo. Cả bốn đều phát hiện lỗi trước sửa. Môi trường kiểm tra dùng logging chuẩn và thay thế phần nhập phân tích kỹ thuật không dùng trong ca này. Chưa chạy toàn bộ pytest hoặc CI. Chưa sửa mã nguồn của repo. Các lệnh pytest ở trên dành cho môi trường dự án có đủ phụ thuộc. Các ví dụ không đo lợi nhuận thật.

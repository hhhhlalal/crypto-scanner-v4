# Chạy nhanh module Training & Backtest

Alpha.17 đánh giá lợi ích của nhãn bổ sung. Cập nhật source, khởi động lại
scanner và Training App; giữ nguyên DB/model/`.env`. Chạy:

```powershell
python learning_cli.py --version
python learning_cli.py learning-efficacy-status
python learning_cli.py learning-efficacy-report
```

Version phải là `4.0.0-alpha.17-learning-efficacy`. Hai lệnh chỉ đọc kết quả
lần train trước; `report` thêm tối đa 20 lần gần nhất, không train hay chấm
lại holdout. `not_run` lúc mới nâng cấp là bình thường. Daily job sẽ tự so
sánh khi có nhãn augmentation và đủ holdout paper; muốn thử thủ công khi đã
đủ dữ liệu, chạy `python learning_cli.py train-economic --candidate-only`.

Dashboard thêm bảng **Nhãn bổ sung có giúp model học tốt hơn?**. Kết quả
`improved` còn phải vượt các gate hiện có để thay model shadow; các trạng
thái thiếu bằng chứng/kém hơn giữ candidate. Đặt
`LEARNING_EFFICACY_ENABLED=false` rồi khởi động lại để bỏ phần train đối
chứng và ngừng bổ sung proxy vào các lần train mới; việc thu mẫu vẫn chạy.
Chi tiết tại [CHANGELOG_V4_ALPHA17.md](CHANGELOG_V4_ALPHA17.md).

Alpha.16 thêm active paper learning. Cập nhật source rồi khởi động lại scanner
và Training App; giữ DB, model và `.env` hiện có. Chạy:

```powershell
python learning_cli.py --version
python learning_cli.py feedback-update
python learning_cli.py active-learning-report
python learning_cli.py active-learning-status
```

Version phải là `4.0.0-alpha.16-active-paper-learning`. Scanner tự chọn các
mẫu shadow mới; lệnh báo cáo không tạo mẫu hay train. Dashboard thêm bảng
**Chọn mẫu để học**. Ban đầu `no_data`, chưa có lần train mới hoặc số nhãn bổ
sung bằng 0 là bình thường: cần setup mới, hết horizon và đủ dữ liệu train
gốc. Không xóa DB hoặc nới gate để tăng số mẫu.

Muốn giữ việc chọn mẫu nhưng chưa dùng nhãn vào train, đặt
`ACTIVE_LEARNING_TRAINING_ENABLED=false` rồi khởi động lại. Đặt
`ACTIVE_LEARNING_ENABLED=false` để dùng chọn mẫu hash có giới hạn và ngừng
augmentation. Chi tiết cách đọc báo cáo và kiểm tra trên DB đang chạy tại
[CHANGELOG_V4_ALPHA16.md](CHANGELOG_V4_ALPHA16.md).

Alpha.15 theo dõi drift và điều chỉnh lịch học khi đã đủ phản hồi paper:

```powershell
python learning_cli.py --version
python learning_cli.py feedback-update
python learning_cli.py drift-report
python learning_cli.py drift-status
```

`drift-report` cập nhật báo cáo và số lần xác nhận; chạy lặp cùng dữ liệu
không tạo xác nhận mới và không train. Scanner thực hiện refresh trong daily
maintenance hiện có. Dashboard thêm bảng drift dưới phần feedback.
`insufficient_evidence` là bình thường khi model chưa có hai nhóm dự báo đủ
thời gian quan sát. Không xóa DB hoặc backfill dự báo để lấp số mẫu.
Muốn chỉ theo dõi, đặt `DRIFT_AUTO_REFRESH=false` trong `.env` rồi khởi động
lại scanner. Chi tiết ngưỡng, giới hạn và kiểm tra kết quả tại
[CHANGELOG_V4_ALPHA15.md](CHANGELOG_V4_ALPHA15.md).

Alpha.14 thêm payoff theo setup và khoảng dự báo paper. Sau cập nhật source:

```powershell
python learning_cli.py economic-status
python learning_cli.py train-economic --candidate-only
python learning_cli.py backtest-economic
python learning_cli.py economic-forward-report
```

`--candidate-only` kiểm tra huấn luyện mà giữ nguyên model shadow hiện tại.
`backtest-economic` đọc model shadow đang active, không đọc candidate vừa tạo.
Model cũ vẫn dùng được và báo `legacy_global`; sau đủ dữ liệu và vượt gate,
daily training mới có thể thay model shadow bằng `conditional_ridge`.
Chi tiết tại [CHANGELOG_V4_ALPHA14.md](CHANGELOG_V4_ALPHA14.md).

Alpha.13: giữ scanner chạy bằng `python main.py`, sau đó chạy:

```powershell
python learning_cli.py feedback-update
python learning_cli.py feedback-status
python learning_cli.py economic-forward-report
```

Snapshot chỉ bắt đầu từ các setup mới sau nâng cấp. `no_data` hoặc thiếu
dự báo model ban đầu là bình thường; không có backfill thành bằng chứng forward.
Xem [CHANGELOG_V4_ALPHA13.md](CHANGELOG_V4_ALPHA13.md) để đọc tỷ lệ bao phủ,
nhãn còn chờ và điều kiện kiểm tra trước phiên bản tiếp theo.

Alpha.11–12: chạy `python learning_cli.py execution-lab`, sau đó
`python learning_cli.py policy-status`. Luồng đăng ký challenger, canary và
rollback nằm trong [CHANGELOG_V4_ALPHA12.md](CHANGELOG_V4_ALPHA12.md).
Policy mới chỉ chạy trong registry shadow; chưa có thay đổi vốn paper.

Module mặc định chạy ở chế độ `paper`: tự ghi dữ liệu, tạo candidate và chỉ
thăng hạng model khi vượt các cổng kiểm định. Nó không đặt lệnh tiền thật.

## 1. Cài đặt

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Linux/macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Giữ `LEARNING_MODE=paper` trong `.env`. Push điện thoại mặc định tắt; scanner,
paper tracker và Training App vẫn chạy bình thường. Chỉ khi muốn nhận ntfy mới
đặt `NTFY_ENABLED=true` và điền `NTFY_TOPIC`. Dữ liệu thị trường public không
yêu cầu API key.

Sau khi nâng cấp, kiểm tra chắc chắn PowerShell đang chạy đúng v4 alpha:

```powershell
python main.py --version
python learning_cli.py --version
python learning_cli.py -h
```

Hai lệnh version phải trả về
`Crypto Scanner 4.0.0-alpha.14-conditional-payoff`, và phần help phải có
`paper-board`, `paper-account`, `policy-lab`, `economic-status`,
`regime-evaluation`, `feedback-update`, `economic-forward-report` cùng `training-jobs`. Nếu không, đó là dấu hiệu đang chạy
file cũ hoặc đang đứng nhầm thư mục.

Nếu nâng cấp từ bản cũ và đã có `.env`, không chép đè file chứa topic/key;
chạy `.\upgrade_realtime_v3.ps1` để thêm cấu hình quét 60 giây, cache và
setup A/B.

## 2. Tạo dataset lịch sử

Nên lấy ít nhất 12-18 tháng để có đủ EMA200 khung 1D và nhiều trạng thái thị
trường. Ví dụ:

```bash
python learning_cli.py collect --symbols "BTC/USDT,ETH/USDT,SOL/USDT" --timeframes "15m,1h,4h,1d" --since "2025-01-01"
python learning_cli.py bootstrap --stride 4
python learning_cli.py resolve
python learning_cli.py status
```

`collect` đồng thời tải OHLCV và lịch sử funding settlement. `bootstrap` tái
tạo đúng feature có sẵn tại từng thời điểm; `stride 4` chụp
mỗi 4 nến 15m, tức một mẫu/giờ/coin. Nhãn đọc toàn bộ 48 nến 15m tiếp theo
(12 giờ). Mẫu ở cuối dataset chưa đủ tương lai sẽ giữ trạng thái `PENDING`.

Sau khi có ba coin nền, tự bổ sung 15 coin thanh khoản cao chưa tồn tại đủ
trong database:

```powershell
python learning_cli.py collect --top-liquid 15 --new-only --timeframes "15m,1h,4h,1d" --since "2025-01-01"
python learning_cli.py bootstrap --stride 4 --max-samples 2000
python learning_cli.py status
python learning_cli.py train
```

Top-N được xếp theo quote volume 24h tại thời điểm chạy, chỉ lấy perpetual
USDT Futures, bỏ stablecoin/token đòn bẩy và chống trùng base coin. Vì thanh
khoản thay đổi theo thời gian, cách này bền hơn một danh sách hard-code.

Nếu database của bạn đã có OHLCV và chỉ thiếu funding, không cần tải lại nến:

```powershell
python learning_cli.py collect-funding --top-liquid 50 --since "2025-01-01"
python learning_cli.py backtest
python learning_cli.py status
```

Backtest sẽ cộng/trừ funding đúng dấu LONG/SHORT và đúng các kỳ settlement
nằm giữa entry–exit. Dữ liệu settlement tương lai chỉ dùng tính PnL, không
được đưa vào feature tại thời điểm ra tín hiệu.

## 3. Train và kiểm định

Theo dõi forward-test của mọi setup LONG/SHORT (tự chạy khi `main.py` đang
chạy, không đặt lệnh thật):

```powershell
python learning_cli.py paper-status
python paper_board.py
python paper_board.py --watch --interval-seconds 5
python learning_cli.py paper-trades --limit 20
```

`paper_board.py --watch` nên chạy ở terminal thứ hai. Có thể double-click
`start_paper_board.bat`; subcommand `learning_cli.py paper-board` vẫn được giữ.
Board tách rõ setup chờ khớp,
LONG đang mở và SHORT đang mở; hiển thị PnL giá so với actual entry, gross-R,
net-R ước tính, khoảng cách TP1/SL và funding kỳ tới. Dòng `mark live` là giá
quan sát mới nhất từ scanner; `nến đóng` là fallback. PnL này chưa nhân đòn
bẩy và không dùng để kết luận TP/SL.

Từ v4 alpha, có thể thay màn hình terminal thứ hai bằng dashboard local:

```powershell
python training_app.py
```

App tự mở tại `http://127.0.0.1:8765`, tự refresh và gom account, setup chờ,
Long/Short đang chạy, lịch sử PnL, lifecycle cùng trạng thái training trên một
màn hình. App chỉ đọc snapshot; scanner vẫn là tiến trình ghi dữ liệu.

Tài khoản giả định mặc định bắt đầu với 100 USDT. Mở màn hình riêng:

```powershell
python paper_account.py --watch --interval-seconds 5
python learning_cli.py paper-account-history --limit 20
```

Mỗi lệnh chỉ được cấp vốn sau khi khớp entry. Risk tại SL và margin của một
lệnh đều bị chặn tối đa 1% balance; PnL USDT đã tính notional theo max leverage
của coin và đã trừ chi phí/funding qua net-R.

Tổng risk-at-stop của mọi lệnh mở mặc định không vượt 4% balance và riêng
LONG/SHORT không vượt 3%. Khi còn ít risk, bot thu nhỏ lệnh; khi hết risk,
setup vẫn được theo dõi outcome nhưng không được cộng vào tài khoản.

Cuối board có các event gần nhất, kể cả khi hiện không còn lệnh sống. Ntfy
cũng gửi riêng một lần khi entry được chạm/khớp hoặc lệnh đạt TP, SL, hòa vốn,
time-stop hay hết hạn không khớp.

Các tỷ lệ quan trọng:

- `fill_rate_pct`: số setup đã khớp / số setup đã có kết luận entry;
- `tp_rate_after_fill_pct`: số TP1 / số lệnh đã đóng sau khi fill;
- `sl_rate_after_fill_pct`: số SL / số lệnh đã đóng sau khi fill;
- `no_fill_total`: setup hết hạn mà không khớp entry hoặc thiếu confirmation;
- `average_net_r_closed`: R trung bình sau fee, slippage và funding.

Dữ liệu bắt đầu tích lũy từ lúc cài v3.4; các thông báo cũ không có snapshot
đầy đủ sẽ không bị bot dựng ngược thành paper trade giả.

Trước khi đánh giá setup theo lifecycle v3.3, chấm lại các TradePlan đã lưu
vào một bảng policy riêng (không sửa outcome cũ):

```powershell
python learning_cli.py replay-plans
python learning_cli.py analyze-outcomes
python learning_cli.py policy-lab
python learning_cli.py policy-lab --latest
python learning_cli.py meta-status
```

Nếu `eligible=0`, database lịch sử của bạn chỉ có feature/nhãn hướng và chưa
từng snapshot TradePlan; bot sẽ không bịa plan lịch sử từ OHLCV. Hãy tiếp tục
paper forward-test để tích lũy setup thật.

Chạy thử pipeline nhưng tuyệt đối không đưa model vào scanner:

```bash
python learning_cli.py train --force --candidate-only
```

Chạy chuẩn sau khi đã có tối thiểu 500 mẫu, 30 ngày dữ liệu và cả hai lớp
nhãn tăng/giảm:

```bash
python learning_cli.py train
python learning_cli.py backtest
python learning_cli.py status
```

Khi `meta-status` có ít nhất 300 filled outcome, hai lớp thắng/thua và 30 ngày:

```powershell
python learning_cli.py train-meta
```

Meta-label trả lời câu hỏi “setup đã có hướng này có đáng nhận không?”. Nó
dùng feature tại lúc signal, không dùng MFE/MAE/actual entry làm đầu vào và
chỉ lưu candidate để kiểm định thủ công.

Economic model alpha.6 học riêng xác suất setup khớp và xác suất có net-R
dương sau khi khớp:

```powershell
python learning_cli.py economic-status
python learning_cli.py train-economic
python learning_cli.py backtest-economic
```

Kết quả chỉ chạy shadow và được lưu cùng paper trade để forward-validate. Nó
không lọc/rerank setup, không đổi Entry/TP/SL và không tác động vốn giả định.

Kiểm tra nút thắt entry và candidate research-only:

```powershell
python learning_cli.py entry-policy-lab
python learning_cli.py entry-policy-lab --latest
```

`observed_active` cho biết tỷ lệ không chạm vùng, chạm nhưng không xác nhận và
đã fill. Từ 120 outcome terminal + 2 ngày quan sát, lab chạy preview trên phần
research cũ hơn và giữ holdout khóa kín. Hãy đọc `preview_leader` như một giả
thuyết shadow, không phải candidate đã vượt OOS. Đến 300 outcome + 30 ngày,
lab mới mở quy trình research/purge/holdout đầy đủ. Trong cả hai giai đoạn bot
không tự đổi quy tắc entry live.

Alpha.9 có thêm Outcome Factory để tận dụng OHLCV lịch sử mà không phải chờ
đủ hàng trăm outcome forward mới bắt đầu nghiên cứu:

```powershell
python learning_cli.py outcome-factory-status
python learning_cli.py outcome-factory
python learning_cli.py outcome-factory-status
```

Factory mặc định chỉ xử lý 2 coin × 64 mốc và tối đa khoảng 45 giây mỗi daily
job. Nó tiếp tục từ cursor sau khi restart, dùng rule-based scorer không load
model active, và gắn mọi mẫu là `historical_ohlcv_proxy/research_only`. Do lịch
sử không có order book, taker-flow, sentiment và derivatives point-in-time,
đây chỉ là dữ liệu proxy để tạo giả thuyết/shadow; paper forward vẫn là bằng
chứng chính để mở holdout hoặc quyết định thay policy.

Alpha.10 đánh giá riêng hiệu suất trong từng regime từ chính feature snapshot
tại signal-time:

```powershell
python learning_cli.py regime-evaluation
python learning_cli.py regime-evaluation --source paper
python learning_cli.py regime-evaluation --source historical --no-backfill
python learning_cli.py regime-evaluation --latest
```

Hai trục `trend_regime` và `volatility_regime` được giữ độc lập; báo cáo cũng
giữ `paper_forward` và `historical_proxy` ở hai dataset riêng. Segment chưa đủ
30 terminal outcome và 10 fill vẫn được hiện để quan sát nhưng mang nhãn
`descriptive_only`, không thể tự thay đổi policy.

Candidate chỉ thành active model nếu đạt AUC/Brier tối thiểu, có ít nhất 20
lệnh ngoài mẫu, expectancy dương sau chi phí, và không kém model hiện tại về
calibration, expectancy hoặc drawdown. Báo cáo `backtest` không dùng phần
train/calibration.

## 4. Bật vòng tự học liên tục

```bash
python main.py
```

Mỗi chu kỳ scanner sẽ ghi nến đã đóng và feature point-in-time. Chuỗi thông
báo đầy đủ chỉ gửi ở vòng đầu; vòng sau chỉ có setup mới/đổi đáng kể. Resolve
outcome vẫn chạy theo chu kỳ, còn training/backtest được claim tối đa một
slot/ngày (mặc định 00:15 UTC) và chạy nền nên LightGBM không chặn nhịp quét.
Mặc định vẫn cần thêm 100 nhãn và chờ ít nhất 24 giờ giữa hai lần train.
Resolver live chỉ lấy một batch nhỏ; Outcome Factory xử lý backlog research ở
daily job nền nên không kéo chậm chu kỳ quét. Có thể giảm
`LEARNING_LIVE_RESOLVE_BATCH_SIZE` nếu máy yếu, hoặc tăng ngân sách factory khi
chạy thủ công lúc scanner đang nghỉ.

Trong lúc `main.py` chạy, monitor intrabar riêng chỉ theo dõi các trade đã
`OPEN` và cảnh báo TP/SL sớm. Nó không xác nhận entry và không ghi outcome
training trước khi nến đóng. Tài khoản giả định đồng thời giới hạn mặc định
tối đa ba exposure trong cùng cụm correlation; lệnh bị chặn vẫn được tracker
theo dõi để giữ dữ liệu nghiên cứu.

Theo dõi job mà không kích hoạt train thủ công:

```powershell
python learning_cli.py training-jobs --limit 20
```

Các file sinh ra:

- `data/learning.db`: bars, feature snapshots, labels, retest outcomes và
  model registry;
- `models/candidates/`: candidate cùng metadata kiểm định;
- `models/lgbm_trend_predictor.txt`: active model đã vượt promotion gate.
- `models/economic_*_shadow.txt`: hai active economic head chỉ để quan sát.

Nếu đổi định nghĩa feature/strategy, hãy tăng `STRATEGY_VERSION`. Dataset cũ
vẫn được giữ để audit nhưng trainer sẽ không trộn hai phiên bản.

## 5. Nguyên tắc an toàn

- Không dùng `--force` để kết luận chiến lược có lợi nhuận.
- Không chuyển sang tiền thật chỉ dựa trên một backtest; chạy paper forward
  test đủ dài và đối chiếu fee/slippage đúng tier tài khoản.
- Đặt `LEARNING_MODE=live` sẽ khóa auto-promotion. Model mới chỉ được giữ làm
  candidate để kiểm tra thủ công.
- ML chỉ trộn 20% vào điểm tổng; volume-first và các cổng retest/thanh khoản
  vẫn giữ 80% quyền quyết định.

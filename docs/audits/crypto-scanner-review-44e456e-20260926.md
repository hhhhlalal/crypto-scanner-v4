**Kiểm tra crypto-scanner-v4 — commit 44e456e — 26/09/2026**

Kết luận: ưu tiên sửa đường cấp vốn, circuit breaker và tính nhất quán theo thời gian; sau đó giảm tải và hoàn thiện giao diện Windows bằng web app hiện có. APK nên là ứng dụng theo dõi kết nối backend ở giai đoạn sau. Hiện chưa có căn cứ để mở rộng thêm một loạt chiến lược hoặc viết lại engine bằng công nghệ khác.

**Phạm vi và bằng chứng**

Repository: hhhhlalal/crypto-scanner-v4, nhánh main. Commit được kiểm tra: [44e456e7dd5dbd00a747b8e29c9950292e716fcf](https://github.com/hhhhlalal/crypto-scanner-v4/commit/44e456e7dd5dbd00a747b8e29c9950292e716fcf), merge PR #35 lúc 10:36:54 ngày 26/09/2026, giờ Việt Nam. Đã kiểm tra lại main khi kết thúc thu thập bằng chứng; HEAD vẫn là commit này.

PR #35 thay đổi 7 tệp: RiskEngine, CrowdSentimentAnalyzer, PaperPortfolio và các test liên quan. VERSION.txt vẫn là 4.0.0-alpha.22.1-linux-service; cần đồng bộ version/changelog ở bản sửa kế tiếp để dễ truy vết.

Đối chiếu SHA blob với cây GitHub xác nhận 197 tệp trong phạm vi runtime/tests/cấu hình/tài liệu triển khai khớp commit. Phần Python gồm 91 tệp ngoài tests, khoảng 34.075 dòng, và 44 tệp test Python, khoảng 11.076 dòng. Số dòng chỉ dùng đánh giá tổ chức mã, không chứng minh tốc độ chậm.

Các kiểm chứng dùng cơ sở dữ liệu tạm. Không dùng learning.db đang chạy của người dùng, không đo tải mạng thực tế trên VPS/Windows và không đánh giá lợi nhuận thực tế của chiến lược. Bản kiểm tra không thay đổi mã nguồn trên GitHub.

| Nguồn kiểm thử | Kết quả |
|---|---|
| unittest discover trong môi trường Linux/Python 3.12 của phiên kiểm tra | 493 test: 492 qua, 1 không qua |
| Sáu module có test dạng hàm pytest, bổ sung ngoài unittest discovery | 59 qua |
| Tình huống tái hiện riêng | Xác nhận lỗi sizing, LIMITED_RETRY, đổi vốn, HWM theo thời gian, crowd tương lai và crowd quá hạn |
| GitHub CI Ubuntu/Python 3.10 và 3.13 | Thành công |
| GitHub CI triển khai Ubuntu x86 và ARM | Thành công |
| GitHub CI Windows/Python 3.13 | 1 failed, 542 passed, 9 skipped; 66 subtests passed |

Test local không qua là test_sigkill_releases_lock_but_never_leaves_healthy_state. Chạy lại riêng vẫn không qua; chẩn đoán cho thấy môi trường này còn trả /proc của PID sau child.wait() với mã -9. Vì CI Linux và kiểm tra systemd thực đều xanh, chưa coi kết quả local đó là bằng chứng đủ để kết luận lỗi triển khai Linux.

[CI của đúng commit](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/36215351581). Lỗi Windows đã xác nhận trong log CI, không suy từ Linux.

**Các lỗi cần ưu tiên**

P1 ở đây nghĩa là sửa trước khi phát hành bản ứng dụng và trước khi dùng kết quả paper để quyết định thay đổi chiến lược. Các vấn đề chưa nối vào runtime được ghi rõ là rủi ro trước tích hợp.

**1. P1 — RiskEngine đã viết nhưng chưa được dùng để cấp vốn**

[PaperPortfolio._allocate](https://github.com/hhhhlalal/crypto-scanner-v4/blob/44e456e7dd5dbd00a747b8e29c9950292e716fcf/learning/paper_portfolio.py#L1058-L1194) vẫn tính notional_by_risk = risk_budget / stop_fraction. Phí, slippage và funding chưa nằm trong mẫu số. RiskEngine chỉ được import ở tệp này, không có lời gọi calculate_trade_risk trong đường runtime. WaveTrackerAgent.calculate_position_sizing cũng vẫn giữ công thức riêng.

Đã chạy chính _allocate với tài khoản 100 USDT, entry 100, stop 99, trần margin 1% và snapshot max leverage 100x:

| Đại lượng | Kết quả |
|---|---:|
| Ngân sách rủi ro | 1,000 USDT |
| Notional được cấp | 100,000 USDT |
| Lỗ giá tại stop | 1,000 USDT |
| Phí/slippage hai chiều, tổng 0,12% notional | 0,120 USDT |
| Tổng lỗ ước tính tại stop, chưa funding | 1,120 USDT |

Không phải mọi lệnh đều vượt ngân sách: margin cap có thể làm size thấp hơn. Tuy nhiên trường hợp hợp lệ ở trên chứng minh giới hạn net risk 1% chưa được giữ.

Sửa: cho preview và paper execution gọi cùng một dịch vụ sizing. Budget phải tính từ risk equity bảo thủ, phần còn lại của trần tổng/cùng hướng, multiplier của circuit breaker; sau đó chia cho khoảng stop cộng chi phí bất lợi mỗi đơn vị. Làm tròn xuống theo quy tắc sàn rồi kiểm tra lại budget.

Lưu ý khi nối engine mới: snapshot hiện tại không cung cấp trực tiếp remaining_same_side_open_risk_usdt mà RiskEngine mong đợi; phải dựng snapshot theo side, tránh âm thầm dùng giá trị mặc định. Funding dùng để sizing cần là ước tính tích lũy trên thời gian nắm giữ phù hợp, không mặc nhiên chỉ một kỳ. Giữ riêng stop_risk và total_risk_at_stop; net_r hiện có được chuẩn hóa theo rủi ro giá, vì vậy không thay actual_risk bằng rủi ro gồm phí rồi nhân net_r cũ, gây tính phí sai lần nữa.

**2. P1 — LIMITED_RETRY chưa giảm mức cấp vốn**

[Circuit breaker](https://github.com/hhhhlalal/crypto-scanner-v4/blob/44e456e7dd5dbd00a747b8e29c9950292e716fcf/learning/paper_portfolio.py#L579-L637) trả budget_multiplier = 0.5 sau cooldown. _allocate chỉ kiểm tra allowed và không áp multiplier này.

Tái hiện sau ba lệnh thua:

- Equity: 98,5 USDT.
- State: LIMITED_RETRY; multiplier: 0,5.
- Risk budget và actual_risk thực được cấp: 0,985 USDT.
- Budget đúng với nửa mức rủi ro: 0,4925 USDT.
- Trường status vẫn trả PASSED do nhánh allowed and not reasons được xét trước nhánh LIMITED_RETRY.

Sửa: áp multiplier trước tất cả giới hạn sizing, đồng bộ status với state. Giới hạn số lệnh thăm dò đồng thời bằng cơ chế cấp quyền trong cùng transaction, tránh nhiều fill cùng vượt qua trạng thái thử lại trước khi có outcome mới. Đưa cooldown và retry policy vào cấu hình có kiểm tra giá trị; hiện cooldown đang dùng fallback 4 giờ trong code.

**3. P1 — Đổi vốn tài khoản mới có thể tự kích hoạt drawdown giả**

[configure_initial_capital](https://github.com/hhhhlalal/crypto-scanner-v4/blob/44e456e7dd5dbd00a747b8e29c9950292e716fcf/learning/paper_portfolio.py#L272-L296) cập nhật initial/realized balance nhưng không cập nhật equity_high_water_mark_usdt.

Tái hiện trên tài khoản chưa có giao dịch: khởi tạo 100 rồi cấu hình về 50 USDT. Equity là 50, HWM vẫn 100; circuit breaker báo drawdown 50% và BLOCKED_DRAWDOWN_LIMIT dù chưa thua lệnh nào.

Sửa: với tài khoản còn nguyên trạng, cập nhật đồng thời vốn, HWM và trạng thái breaker. Tài khoản có lịch sử vẫn phải giữ quy tắc không được đặt lại vốn để xóa kết quả giao dịch.

**4. P1 — Snapshot hiển thị có tác dụng ghi và làm HWM nhìn thấy tương lai**

[_equity_state](https://github.com/hhhhlalal/crypto-scanner-v4/blob/44e456e7dd5dbd00a747b8e29c9950292e716fcf/learning/paper_portfolio.py#L450-L476) luôn đọc HWM hiện tại của account và có thể ghi HWM mới. snapshot gọi hàm này với prefer_live=True rồi gọi circuit breaker có thể ghi audit/state. Vì thế đường được UI mô tả là read-only có thể thay đổi trạng thái bền vững.

Tái hiện: tính equity ở thời điểm T với HWM 100; tạo mark live tại T+1 giờ làm snapshot ghi HWM 120; gọi lại cùng phép tính ở T. Equity tại T vẫn 100 nhưng HWM trở thành 120, drawdown đổi từ 0% thành 16,6667%.

Điều này có thể làm recovery/backfill hoặc allocation xử lý sự kiện cũ phụ thuộc vào lần mở dashboard sau đó.

Sửa: tách tính snapshot thuần đọc khỏi cập nhật risk ledger. HWM có event_time/observed_at và truy vấn tại đúng as_of; mọi thay đổi breaker/HWM thuộc worker quản lý tài khoản. Nếu muốn circuit breaker phản ứng theo mark live, thiết kế thành luồng sự kiện rủi ro riêng, có thứ tự và timestamp rõ ràng. Dashboard chỉ đọc.

**5. P2 trước tích hợp — CrowdSentimentAnalyzer chưa nối vào scanner, kiểm tra thời gian chưa đủ**

Tìm call site cho thấy [crowd_sentiment.py](https://github.com/hhhhlalal/crypto-scanner-v4/blob/44e456e7dd5dbd00a747b8e29c9950292e716fcf/learning/crowd_sentiment.py) hiện được gọi bởi test, chưa bởi ScannerCore/pipeline/dashboard. Vì vậy việc merge chưa khiến bot thực sự thu thập và học thêm tâm lý đám đông.

Hai tái hiện trên API mới:

| Dữ liệu đưa vào | Kết quả hiện tại |
|---|---|
| Snapshot nằm sau as_of 60 giây | TREND_SUPPORTED_BULLISH, evidence 0,75, is_stale=False |
| Snapshot cũ hơn as_of 600 giây | Vẫn TREND_SUPPORTED_BULLISH và evidence 0,75; chỉ gắn is_stale=True |

Nguyên nhân: max(0, as_of - snapshot_time) che mất thời gian âm; nhãn stale không ngăn dữ liệu tham gia kết luận. Mức 0,75 trong module là evidence_strength, không phải xác suất thắng đã hiệu chuẩn.

Sửa: từ chối dữ liệu tương lai; thiếu timestamp/quá hạn phải hạ chất lượng hoặc không kết luận. Lưu provenance riêng cho từng nguồn OI, funding, taker flow. Nối module theo shadow: ghi, hiển thị, đánh giá; chỉ thay score/capital sau thử nghiệm ngoài mẫu và forward trial.

Hạn chế mô hình cũng cần làm rõ: giá nằm trên EMA không đồng nghĩa giá vừa tăng trong cùng cửa sổ với OI 24h; EMA20–EMA50 là độ giãn, chưa phải độ dốc EMA. Muốn phân biệt short covering, thêm price return cùng cửa sổ OI; muốn đo dốc, dùng biến đổi EMA qua thời gian chuẩn hóa ATR. Ưu tiên độ tin cậy dữ liệu trước thêm nhiều ngưỡng.

**6. P1 cho bản Windows — CI lỗi shutdown của live-price worker**

[Windows job](https://github.com/hhhhlalal/crypto-scanner-v4/actions/runs/36215351581/job/108330114947) thất bại ở test_worker_batches_while_scan_waits_and_stops_cleanly. Log cho thấy wait_for(task, 1) hết thời gian khi tác vụ đang qua asyncio.to_thread; bước dọn TemporaryDirectory tiếp theo gặp WinError 32 trên prices.db.

Đây là lỗi quan sát được trong bài kiểm tra lifecycle. Chưa có profiling Windows để quy toàn bộ nguyên nhân cho một connection leak. Một hướng cần kiểm tra là coroutine bị hủy nhưng công việc SQLite trong thread chưa kết thúc.

Sửa: shutdown có thứ tự; ngừng producer, đợi batch DB đang chạy và đóng connection, rồi mới đóng worker/dọn tài nguyên. Dùng tín hiệu hoàn tất xác định trong test thay cho chỉ ngủ rồi đoán worker đã kết thúc. Chỉ tăng timeout mà không kiểm tra phần ghi đang chạy sẽ dễ che vấn đề.

**Chất lượng test cần cải thiện**

test_preview_and_execution_consistency hiện gọi cùng RiskEngine hai lần với is_preview khác nhau. Nó không so đường WaveTrackerAgent thực tế với PaperPortfolio._allocate thực tế, nên không bắt được lỗi nối engine.

test_reproduce_sizing_fee_omission chỉ tính số học để khẳng định công thức cũ vượt budget. Test drawdown_ignores_equity_peak chỉ khẳng định chưa có closed-position peak. Chúng chưa chứng minh runtime đã sửa.

Nên thêm các kiểm tra tích hợp: preview/execution cùng đầu vào có cùng sizing; SL cộng chi phí không vượt budget dự kiến; LIMITED_RETRY cấp đúng nửa; đổi vốn tài khoản mới không tạo drawdown; đọc dashboard không ghi; kết quả sự kiện T không đổi khi đọc snapshot tương lai; crowd từ tương lai không được dùng. Dùng pytest tests/ -q làm lệnh chuẩn vì unittest discover bỏ sót các test dạng hàm.

**Những nền tảng nên giữ**

Hệ thống đã có chuẩn hóa nến đóng, cutoff theo thời gian, phát hiện dữ liệu thiếu/quá hạn; walk-forward với purge; phí/slippage và funding có dấu khi đánh giá outcome; guard theo cụm tương quan có xét LONG/SHORT; governance/rollback, forward trial; giá live tách khỏi nhãn TP/SL chính thức. Các lớp này cần được bảo vệ khi tinh gọn.

Scanner cũng đã có cache OHLCV theo nến, cache TA, bulk ticker, shortlist derivatives/order book và dùng chung collector cho news monitor trong main. Không nên xây thêm một lớp collector cạnh tranh với luồng hiện tại.

**Giảm tải và tổ chức lại**

Các nhận xét về tải dưới đây là từ call graph và cấu hình; chưa phải kết quả đo CPU/RAM/API trên máy chạy thực tế.

| Hạng mục | Hướng xử lý | Căn cứ và giới hạn |
|---|---|---|
| Ba công thức sizing | Gộp thành một API có đầu vào/đầu ra thống nhất | Giảm lỗi khác nhau giữa preview và execution |
| Dashboard training và Wave Lab | Gộp vào một ứng dụng, giữ tab phục vụ mục đích khác nhau | Hai entrypoint có thể tạo thêm ScannerCore khi chạy đồng thời; giao diện nên gọi cùng backend |
| SCALP | Cho phép tắt ở chế độ chạy gọn nếu chỉ kiểm thử retest 15m | Mặc định SCALP_ENABLED=true và có vòng lấy khung nhỏ riêng; đây là đổi phạm vi chiến lược phải được cấu hình rõ |
| Outcome Factory, entry/exit/execution/regime labs | Giữ mã, đưa tác vụ nghiên cứu sang lịch nền và ưu tiên thấp | Hiện nhiều lab bật mặc định; không phải tất cả chạy trong mỗi scan, nhưng maintenance dùng tài nguyên cùng tiến trình |
| Macro/ORB/Fibonacci | Chạy theo nhu cầu nghiên cứu; đo đóng góp trước đưa vào quyết định | Không cần gọi thêm theo từng giây |
| Snapshot DB | Cache snapshot tài khoản theo sự kiện; UI chỉ cập nhật lớp giá nhẹ | live_board mỗi khoảng 1 giây vẫn đi qua active_board/enrich_board/snapshot; snapshot tính lại thống kê lịch sử |
| Truy vấn breaker | Giữ loss streak/HWM/event cursor được cập nhật theo sự kiện | _circuit_breaker_gate đang tải toàn bộ closed outcomes rồi mới dừng vòng Python tại lệnh không thua |
| Universe | Quét tầng: ticker toàn thị trường, deep scan danh sách chất lượng | TOP_N_SYMBOLS mặc định không giới hạn, min 24h quote volume 300.000 USDT, chu kỳ 60 giây |
| Các vị thế đang mở | Luôn nằm trong tập theo dõi bất kể thứ hạng universe | Tối ưu shortlist không được làm bỏ lệnh đang chạy |
| File lớn | Tách store/repository, risk, lifecycle, presentation theo trách nhiệm | learning/store.py 2.333 dòng, paper_trade_tracker.py 2.183, paper_portfolio.py 1.960; giữ transaction nguyên tử |
| Lịch sử tài liệu/script chẩn đoán | Archive để giảm nhiễu bảo trì | Xóa tệp không được import không giúp đáng kể CPU khi scanner chạy |
| Root session_breakout_lab.py | Giữ shim đến khi hết phụ thuộc import | Đây là compatibility import, không phải hai engine độc lập |

SQLite WAL cho đọc/ghi đồng thời nhưng vẫn chỉ có một writer tại một thời điểm. Vì thế thêm nhiều thread ghi không giải quyết được tranh chấp. Ưu tiên một nơi ghi trạng thái tài khoản, transaction ngắn, batch write và worker nghiên cứu có ngân sách tài nguyên. Chưa có bằng chứng cần Redis, Kafka hay tách nhiều microservice. [Tài liệu SQLite](https://www.sqlite.org/wal.html).

Luồng chấm điểm đang await to_thread theo từng symbol, ML dự đoán một hàng/lần. Có thể thử batch inference và giới hạn số thread sau profiling. Một benchmark tổng hợp nhỏ trong phiên này cho thấy chi phí tuyệt đối rất thấp; không đủ cơ sở coi ML inference là nút thắt chính hoặc hứa tốc độ tăng theo một tỷ lệ cố định.

Trước/sau mỗi tối ưu, đo p50/p95 thời gian từng stage, số request và 429, cache hit, DB lock wait, event-loop lag, tuổi giá live và tuổi lần đánh giá nến đóng của tracker. Chọn mục tiêu phù hợp máy thực tế, rồi so cùng workload và cùng phiên bản chiến lược.

**Cải tiến thuật toán tiếp theo**

1. Đưa trạng thái loại setup lên dashboard. Funnel gồm coin đủ dữ liệu, qua volume/trend, qua liquidity/funding, tạo setup, chạm entry, xác nhận, được cấp vốn và đóng lệnh. Phân biệt không khớp, không được cấp vốn và thua lệnh.
2. Dùng economic learning/payoff và regime evaluation hiện có để đánh giá net expectancy trên mỗi setup, fill rate, payoff khi khớp, MAE/MFE và drawdown. Win rate hoặc số lượng lệnh riêng lẻ không đủ để chọn chính sách.
3. Sau khi sửa timestamp, thu thập crowd/EMA ở shadow và làm ablation: cùng cửa sổ, cùng chi phí, cùng policy, so baseline với từng nhóm feature. Bảo vệ holdout, purge và provenance; không tự mở rộng tập test sau khi thấy kết quả.
4. Khi muốn học nhanh hơn, tận dụng Outcome Factory hiện có để nghiên cứu; giữ dữ liệu historical proxy và paper forward riêng trong báo cáo. Không coi hàng trăm outcome chồng lấn cùng coin/thị trường là hàng trăm quan sát độc lập, không hạ gate chỉ để model sớm báo ready.
5. Stress test danh mục theo cụm tương quan, spread/slippage tăng, funding tích lũy, mất nguồn giá và gaps. Giới hạn rủi ro tại stop là dự toán theo giả định chi phí, không phải đảm bảo tuyệt đối cho mọi gap thị trường.
6. Giữ chiến lược retest làm baseline khi đánh giá nâng cấp. Không thêm nhiều indicator cùng lúc vì sẽ khó xác định phần nào tạo cải thiện và tăng rủi ro tối ưu quá khứ.

**Windows hay APK?**

| Phương án | Quyết định đề xuất |
|---|---|
| Backend Python + dashboard web thống nhất | Là nền tảng nên hoàn thiện ngay sau bản sửa logic |
| Công cụ Windows có launcher/start-stop/log/health | Làm tiếp sau khi Windows CI và các test risk tích hợp xanh |
| Giao diện PWA có thể cài như app | Hướng ưu tiên để tái dùng giao diện trên Windows và điện thoại |
| APK chỉ theo dõi và gửi yêu cầu đến backend | Làm khi API, auth và UI ổn định; phù hợp xem PnL/cảnh báo/trạng thái |
| Mang toàn scanner + ML + DB vào Android để chạy 24/7 | Không phù hợp mục tiêu vận hành hiện tại |

Microsoft hỗ trợ cài web app/PWA thành ứng dụng trên Windows. Đây là khả năng triển khai cho bản nâng cấp, không phải khẳng định dashboard hiện tại đã đủ mọi thành phần PWA. [Tài liệu Microsoft](https://learn.microsoft.com/en-us/microsoft-edge/progressive-web-apps/ux).

Android áp dụng giới hạn đối với tác vụ nền, ảnh hưởng thiết kế chạy liên tục và sử dụng mạng. Dùng điện thoại như client giúp backend tiếp tục hoạt động khi ứng dụng điện thoại bị đóng. [Tài liệu Android](https://developer.android.com/develop/background-work/background-tasks/bg-work-restrictions).

Ứng dụng local hiện mặc định loopback. Khi chuyển sang truy cập từ điện thoại/VPS, cần thiết kế API xác thực và HTTPS cho thao tác có thể đổi dữ liệu paper; kiểm tra Origin hiện có không phải cơ chế đăng nhập.

**Thứ tự phát triển đề xuất**

| Đợt | Nội dung | Điều kiện hoàn tất |
|---|---|---|
| A — Sửa tính đúng | Nối risk engine, áp retry multiplier, sửa vốn/HWM, snapshot thuần đọc, timestamp crowd, shutdown Windows | Các tình huống tái hiện thành regression tests kiểm tra đường thật; CI mục tiêu xanh |
| B — Giảm tải | Một collector/backend, UI đọc snapshot, training/lab worker, profiling và scan tầng | Đo được cải thiện p95/DB wait/request trên cùng workload; không thay ngầm kết quả chiến lược |
| C — Hoàn thiện sản phẩm | Một dashboard, Windows launcher/PWA, cấu hình và log dễ đọc | Restart/recovery/shutdown, nâng cấp và khôi phục dữ liệu đã kiểm tra |
| D — Đánh giá chiến lược | Crowd shadow, rejection funnel, ablation/regime/payoff | Có bằng chứng OOS và paper forward cho thay đổi được đề xuất |
| E — APK client | Theo dõi danh mục, nhận cảnh báo, thao tác qua API | Backend/API ổn định và truy cập từ xa có kiểm soát |

Ưu tiên gần nhất là đợt A. Sau đó có thể làm giao diện Windows gọn trong lúc thu thập dữ liệu shadow, thay vì chờ đạt một mốc outcome mới bắt đầu cải thiện trải nghiệm.


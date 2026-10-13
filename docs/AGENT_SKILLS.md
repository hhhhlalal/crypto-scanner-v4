# Skills nghiên cứu và phát triển crypto-scanner

Đã nhập 14 skill từ 6 repository, cố định theo commit nguồn ngày 13/10/2026. Đây là công cụ cho AI hỗ trợ phát triển và nghiên cứu; các skill không được gọi trong vòng xử lý quote hoặc khớp lệnh của bot.

## Chọn skill theo công việc

| Skill | Nguồn | Dùng cho |
|---|---|---|
| [backtesting-frameworks](../.agents/skills/backtesting-frameworks/SKILL.md) | [wshobson/agents](https://github.com/wshobson/agents) | P9: replay, chi phí, kiểm tra ngoài mẫu |
| [risk-metrics-calculation](../.agents/skills/risk-metrics-calculation/SKILL.md) | wshobson/agents | P9–P10: drawdown, CVaR, tương quan danh mục |
| [async-python-patterns](../.agents/skills/async-python-patterns/SKILL.md) | wshobson/agents | P11: I/O, hàng đợi, hủy tác vụ và WebSocket |
| [python-performance-optimization](../.agents/skills/python-performance-optimization/SKILL.md) | wshobson/agents | P11: đo và tối ưu điểm nghẽn |
| [statistical-analysis](../.agents/skills/statistical-analysis/SKILL.md) | [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills) | P9–P10: hiệu ứng, độ bất định, thiết kế phép so sánh |
| [statsmodels](../.agents/skills/statsmodels/SKILL.md) | K-Dense-AI/scientific-agent-skills | P9–P10: chuỗi thời gian, HAC và sai số theo cụm |
| [shap](../.agents/skills/shap/SKILL.md) | K-Dense-AI/scientific-agent-skills | P10: giải thích mô hình đã đánh giá |
| [property-based-testing](../.agents/skills/property-based-testing/SKILL.md) | [trailofbits/skills](https://github.com/trailofbits/skills) | Quy tắc cấp vốn, làm tròn, bảo toàn số dư |
| [differential-review](../.agents/skills/differential-review/SKILL.md) | trailofbits/skills | Review commit/PR và nguy cơ hồi quy |
| [superpowers-systematic-debugging](../.agents/skills/superpowers-systematic-debugging/SKILL.md) | [obra/superpowers](https://github.com/obra/superpowers) | Debug với đầy đủ tài liệu upstream |
| [verification-before-completion](../.agents/skills/verification-before-completion/SKILL.md) | obra/superpowers | Kiểm tra bằng chứng trước khi báo hoàn tất |
| [gh-fix-ci](../.agents/skills/gh-fix-ci/SKILL.md) | [openai/skills](https://github.com/openai/skills) | Đọc và sửa lỗi GitHub Actions |
| [playwright](../.agents/skills/playwright/SKILL.md) | openai/skills | Kiểm tra dashboard/PWA bằng trình duyệt thật |
| [skill-creator](../.agents/skills/skill-creator/SKILL.md) | [anthropics/skills](https://github.com/anthropics/skills) | Viết, kiểm tra và cải thiện skill riêng |

## Sử dụng trong workspace

Mở lại repository trong Antigravity hoặc bắt đầu phiên Codex mới để công cụ làm mới danh sách `.agents/skills/*/SKILL.md`. Chọn skill theo công việc và mở tài liệu tham chiếu khi cần; không nạp toàn bộ 14 bộ vào mỗi tác vụ. Việc đưa file vào GitHub không cài plugin vào tài khoản ChatGPT hoặc cài công cụ vào máy tính.

Codex có thêm skill điều phối `$crypto-company` và 5 custom agent native. Xem [cách kích hoạt và gọi nhóm](CODEX_AGENTS.md). Skill này chỉ kích hoạt khi gọi rõ ràng; các skill nghiên cứu trong bảng vẫn được chọn theo từng công việc.

Ví dụ yêu cầu AI trong workspace:

> Dùng backtesting-frameworks và statistical-analysis để thực hiện P9. So sánh hai danh mục paper độc lập trên cùng luồng cơ hội; tính phí, funding và slippage; cố định phép thử trước holdout; báo độ bất định với dữ liệu phụ thuộc theo thời gian.

> Dùng property-based-testing để kiểm tra risk_engine và _portfolio_sizing: tổng rủi ro không vượt ngân sách, khối lượng sau làm tròn hợp lệ và số dư được bảo toàn. Giữ một lần vào lệnh, không DCA.

> Dùng async-python-patterns và python-performance-optimization để đo p50/p95/p99 trước khi tối ưu luồng quote. Giữ nghiên cứu và huấn luyện ngoài luồng xử lý lệnh.

## Tương thích và điều chỉnh cục bộ

- Thêm `when_to_use`, `allowed-tools` khi thiếu và `version: 1.0.0` cho hợp đồng AG Kit. Đây là phiên bản tích hợp cục bộ; commit và phiên bản upstream được lưu riêng.
- Giữ skill `systematic-debugging` hiện có. Bản đầy đủ từ Superpowers có tên `superpowers-systematic-debugging`; liên kết sang TDD dùng `tdd-workflow` hiện có.
- Playwright dùng wrapper trong repository. Cần Node.js/npm và browser; trên Windows, wrapper Bash cần Git Bash hoặc WSL. Chỉ xác nhận kiểm tra UI sau khi thực sự chạy browser.
- `gh-fix-ci` cần GitHub CLI đã xác thực. Công cụ GitHub của môi trường AI có thể được dùng thay thế cho thao tác được hỗ trợ.
- Các ví dụ khoa học mới có yêu cầu Python 3.12+ và bộ thư viện riêng. Tạo môi trường nghiên cứu độc lập khi chạy chúng; không chép các lệnh cài đặt vào `requirements.txt` của bot.
- `skill-creator` có công cụ eval dành cho Claude. Chỉ chạy khi runtime và tài khoản tương thích; không coi bản import là đã kiểm chứng hiệu quả bằng LLM eval. Validator cục bộ nhận thêm trường AG Kit và đọc UTF-8 để dùng trên Windows.
- Ví dụ risk metrics dùng mặc định 252 kỳ/năm. Chọn hệ số theo tần suất lợi suất crypto thực tế; không dùng mặc định đó cho dữ liệu intraday. Mẫu bootstrap độc lập cần được thay bằng thiết kế phù hợp khi có phụ thuộc thời gian. SHAP không thay thế đánh giá ngoài mẫu hoặc chứng minh nhân quả.
- Mẫu backtest có thể cộng thêm vị thế. Khi áp dụng cho bot này, giữ quy tắc single-entry, không DCA và các giới hạn rủi ro đã có.

## Nguồn và cập nhật

[upstream.lock.json](../.agents/skills/upstream.lock.json) ghi repository, commit, đường dẫn, Git blob SHA-1 gốc, SHA-256 cục bộ và những điều chỉnh cho mỗi skill. Giữ các file `LICENSE`, `UPSTREAM_LICENSE.txt` và `NOTICE` đi kèm. Bộ Trail of Bits có giấy phép CC-BY-SA-4.0; các bản được điều chỉnh giữ giấy phép và ghi nhận nguồn đó. Các nguồn khác giữ giấy phép được cung cấp tại từng thư mục.

Khi cập nhật, đọc diff từ commit đã khóa, nhập lại đủ các file đi kèm, áp dụng lại điều chỉnh tương thích và cập nhật hash. Không chạy installer hoặc nâng cấp tất cả các bộ theo `main` một cách tự động.

Kiểm tra từ thư mục gốc:

```bash
python .agents/scripts/dependency_graph.py
python .agents/scripts/generate_manifest.py
python .agents/scripts/generate_manifest.py --check
python .agents/scripts/dependency_graph.py --check
python .agents/scripts/validate_kit.py
```

Việc nhập skill chuẩn bị công cụ cho P9–P11; phần thuật toán và bằng chứng lợi nhuận của các mốc đó vẫn cần được triển khai và đánh giá riêng.

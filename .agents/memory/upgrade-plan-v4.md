---
type: reference
created: 2026-10-14
updated: 2026-10-14
status: completed
source: ke_hoach_nang_cap_crypto_scanner_v4.md
---

# Kế hoạch Nâng cấp Crypto Scanner v4 — Trạng thái Thực thi (Hoàn tất)

Kế hoạch gốc: `ke_hoach_nang_cap_crypto_scanner_v4.md` (88 dòng, lập 14/10/2026).
Phiên bản cơ sở: `4.0.0-alpha.32-p8-sizing-correctness`.
Trạng thái: **100% HOÀN THÀNH TẤT CẢ CÁC GIAI ĐOẠN**.

---

## Bảng Tổng kết Tiến độ theo Giai đoạn

| Mã     | Hạng mục                                                                                              | Trạng thái | Bằng chứng Kiểm thử |
| ------ | ------------------------------------------------------------------------------------------------------ | ---------- | -------------------- |
| **GĐ 1.1** | Tách ghi DB khỏi `GET /api/live_prices`                                                               | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |
| **GĐ 1.2** | `snapshot()` / `equity_state()` thuần đọc (`mutate=False` mặc định trên UI)                          | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |
| **GĐ 1.3** | Tối ưu truy vấn `consecutive_losses` → O(1)                                                          | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |
| **GĐ 2.1** | Xóa `strategies/`, script rác (`cleanup_dead_files.ps1`)                                              | ✅ Hoàn tất | Đã xóa và verify test |
| **GĐ 2.2** | Sửa CQRS queries (`core/queries/*`) khớp schema SQLite thực tế                                         | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |
| **GĐ 2.3** | `GEMINI_MODEL` env var + fallback logger/HTTP                                                         | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |
| **GĐ 2.4** | Xóa code rác (`system_config.py`, `ai/*loop*.py`), dọn `[LL-009]`, đồng bộ AG Kit                   | ✅ Hoàn tất | `validate_kit.py`: 0 error |
| **GĐ 3.1** | Đóng gói `collector/` (6 module) và `notifier/` (3 module), xóa 9 file flat tại root                  | ✅ Hoàn tất | Shims & tests pass |
| **GĐ 3.2** | Xóa shims (`predictor_model.py`, `market_correlation.py`); chuyển 85 file `learning/` → 5 subpackages | ✅ Hoàn tất | 1,080 test pytest pass |
| **GĐ 4.1** | Hạch toán Funding thực tế vào Sổ cái (Funded Ledger), liên kết `funding_rates` 8h cycle               | ✅ Hoàn tất | Settle funding pass |
| **GĐ 4.2** | Tích hợp `CrowdSentimentAnalyzer` shadow & Phễu từ chối lên Dashboard và API `/api/scan`             | ✅ Hoàn tất | 15 Node UI test pass |
| **GĐ 5.1** | Token auth `WEB_API_TOKEN` cho POST endpoints                                                         | ✅ Hoàn tất | Đã nghiệm thu Đợt 1 |

---

## Chi tiết Triển khai các Giai đoạn Trọng điểm

### 1. GĐ 2.4 — Dọn dẹp Codebase & Chuẩn hóa Tri thức
- Đã xóa triệt để:
  - `config/system_config.py` (loại bỏ hoàn toàn config xung đột với `base.py`).
  - `ai/autonomous_loop.py`, `ai/self_improving_loop.py`, `ai/smart_alerts.py`.
  - Cập nhật `.agents/memory/lessons-learned.md` xóa bỏ toàn bộ gợi ý DCA [LL-009], bảo toàn nghiêm ngặt định đề **Single-Entry Position Only**.
  - Đồng bộ manifest & dependency graph: `validate_kit.py` xác nhận 0 lỗi, 0 cảnh báo.

### 2. GĐ 3.1 — Đóng gói Collector & Notifier
- Tạo package `collector/` chứa: `models.py`, `universe.py`, `candles.py`, `derivatives.py`, `metadata.py`, `bundle.py`, `__init__.py`.
- Tạo package `notifier/` chứa: `payloads.py`, `formatters.py`, `transport.py`, `__init__.py`.
- Tạo shims tương thích trong `sys.modules` cho các tệp cũ, xóa 9 tệp `_collector_*.py` và `_notifier_*.py` tại root.

### 3. GĐ 3.2 — Phân rã Gói `learning/` & Xóa Shims
- Xóa bỏ `predictor_model.py` và `market_correlation.py`, chuyển toàn bộ call sites sang `scoring.ml_predictor` và `macro_correlation`.
- Di chuyển toàn bộ 85 tệp trong `learning/` vào 5 subpackages chuyên trách:
  - `learning/store/`: Lưu trữ point-in-time, schema SQLite, market data, datasets.
  - `learning/portfolio/`: Sổ cái paper, quản lý vốn P8, replay kinh tế P9.
  - `learning/tracker/`: Vòng đời paper trade, matching giá live, intrabar audit.
  - `learning/governance/`: Quản trị mô hình, chính sách & cohort nghiên cứu.
  - `learning/labs/`: Môi trường thực nghiệm, backtest, regime và scalp research.
- Thiết lập `_LearningRedirectFinder` kết hợp `_AliasLoader` trong `learning/__init__.py` đảm bảo tương thích 100% về module identity cho `unittest.mock.patch` và các module ngoài gọi `learning.<module>`.
- Khắc phục các hàm băm tệp nội bộ (`Path(__file__).parent`) trong `scalp_research`, `market_producers`, `forward_trial`, `research_cohort`, `learning_efficacy` để bảo đảm tính nhất quán của engine fingerprint.

### 4. GĐ 4.1 — Funded Ledger (Hạch toán Funding thực tế)
- Nâng cấp hàm `settle()` trong `learning/portfolio/_portfolio_execution.py` và `economic_portfolio.py`:
  - Đọc lịch sử `funding_rates` thực tế từ SQLite theo chu kỳ 8 tiếng (`00:00`, `08:00`, `16:00` UTC) trong khoảng thời gian vị thế mở.
  - Tính chính xác funding fee phải trả/nhận và ghi nhận trực tiếp vào `funding_pnl_usdt` và `balance_after_usdt`.
  - Cập nhật cờ `runtime_funding_settled = True` khi đã đối soát funding thực tế.

### 5. GĐ 4.2 — Shadow Crowd Sentiment & Phễu Từ chối
- Mở rộng `ScanCycleResult` với `rejection_funnel` và `crowd_hypotheses`.
- Tích hợp `CrowdSentimentAnalyzer` trong chế độ shadow không làm chậm quote/execution path.
- Hiển thị phễu từ chối và giả thuyết đám đông qua `/api/scan`, render trên UI web dashboard (`agent_web/static/app.js`).

---

## Bằng chứng Nghiệm thu (Verification Evidence)

1. **Python Unit & Integration Test Suite (`pytest`):**
   - Lệnh: `python -m pytest tests/ -q`
   - Kết quả: **1080 passed, 9 skipped, 0 failed** trong 311.41s.
2. **Node.js Frontend & UI Test Suite:**
   - Lệnh: `node --test tests/test_dashboard_prices.js tests/test_market_charts.js tests/test_agent_web_ui.js tests/test_research_ui.js`
   - Kết quả: **15 passed, 0 failed** trong 246ms.
3. **AG Kit Structural Validation:**
   - Lệnh: `python .agents/scripts/validate_kit.py`
   - Kết quả: **Summary: 0 error(s), 0 warning(s) - [PASS] Toolkit is structurally valid.**

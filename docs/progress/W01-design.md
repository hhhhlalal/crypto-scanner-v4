# W01 — Thiết kế và baseline

Trạng thái: **Hoàn tất thiết kế**, 14/10/2026. Baseline `9f71b1d`.
Contract: `p8-p11-interface-v1`. Không thay hành vi ứng dụng trong task này.

Native roles đã tham gia: `execution_lead` (tech_lead), `execution_arch`
(architect), `execution_baseline` (reviewer_qa). Coordinator ghi handoff này.

## Quyết định đã chốt

1. **Registry:** stage chỉ thay window, contract/cohort hash; trường kế thừa
   được gửi lại khi bằng giá trị gốc. Khóa family/budget/hypotheses, config,
   engine, cost, scope, thresholds/seed, horizon, embargo. Stage sau phải có
   `start > previous.end + previous.horizon_ms + embargo_ms`. Mặc định embargo
   bằng 0 được ghi rõ cho registration mới; legacy thiếu safety fields chỉ
   được đọc để chẩn đoán, không được chứng nhận. Forward cần holdout đã đăng ký.
   Tạo/evaluate/verify kiểm parent, selection, stage và result binding; không
   sửa lại artifact cũ cho hợp lệ.
2. **Funding v1:** chỉ linear USDT. Event có venue/contract, decimal rate,
   settlement mark USDT, contract size theo base, settlement và received time.
   Exposure theo `fill < settlement <= exit`; partial chỉ giảm exposure khi
   `partial_time < settlement`. Cash delta = `-side_sign * remaining_contracts
   * contract_size_base * settlement_mark_usdt * rate`, LONG=+1, SHORT=-1.
   Known-zero hợp lệ; thiếu/NaN/Inf/inverse contract bị từ chối. Tiền chỉ được
   hạch toán tại arrival/posting time; không sửa ngược quyết định cấp vốn.
   Idempotency theo account/position/contract/settlement, conflict phải báo lỗi.
3. **W03a/W03b:** W03a chỉ calculator/contract thuần, chưa thay schema/ledger.
   W03b thêm cashflow table riêng, giữ UNIQUE event hiện có, cộng vào equity
   theo posting time, không tính funding hai lần khi đóng vị thế. Reserve ước
   tính tách khỏi charge thực. Rollback dùng code hiểu schema với router disabled;
   không reset vốn/trials hoặc phục hồi snapshot vào production.
4. **Runtime:** receipt do process sở hữu scanner tạo sau khởi tạo config/store,
   có run UUID, PID+OS creation/boot identity, startup time/version/commit,
   source/engine/config hashes và DB thực. Hash source trước/sau startup imports
   phải bằng nhau; provenance không đủ thì `loaded_source_verified=false`.
   Status kiểm process identity/readiness/DB, giữ disk identity riêng với startup
   identity. Không dùng git SHA hiện tại để suy ra code process cũ đã load.
   Metrics thiếu mẫu giữ null/count=0. W05a software khác W05b runtime proof.
5. **Capture:** contract prospective biết trước cửa sổ, realized manifest/hash
   biết sau. Expected counts từ cadence đã khóa; ghi gaps/rejections/missing,
   raw lookback từng timeframe, quote/depth/rules/funding/mark/source timestamps.
   Không đổi nhãn observed_feed để cấp quyền; recorder chỉ đọc, không migrate
   DB vận hành. Fingerprint phải bao gồm module tài chính mới trước enrollment.
6. **Pilot:** decision→trade consume + active-position check + P8 allocation
   trong một transaction; recheck TTL/scope/quote/risk trước commit, persisted
   halt và restart idempotency. Bootstrap/hash/research ngoài quote hot path.
   Viết và test code disabled trước freeze; activation sau cùng engine vượt gate.

## Phân công và failure matrix

| Task | Owner / phạm vi | Trường hợp bắt buộc |
|---|---|---|
| W02 | B: experiment_matrix + tests matrix/stage | Override family/budget/hypotheses; overlap; horizon/embargo; unknown fields; sealed legacy tampering; repeat idempotent |
| W03a | A: research_funding + test mới | LONG/SHORT; âm/zero/missing; partial và ties; late arrival; duplicate/conflict; finite values; unsupported contract |
| W05a | C: runtime_probe, readiness, local launcher, Windows/scanner startup khi cần; tests tương ứng | PID reuse; stopped/stale; wrong DB; source changed; future/malformed receipt; disk failure; cancellation/drain |

Không hai writer sửa cùng file. `research_cohort.py` dành cho B ở W04;
schema/calculator A bàn giao trước khi B tích hợp funding. Chạy replay/fingerprint
khi writers đã dừng hoặc checkout riêng. QA mới sau implementation.

## Bằng chứng baseline

Reviewer chạy lại bốn probe trên registry tạm, `SCANNER_SKIP_DOTENV=1`,
`PYTHONPATH=D:\crypto_scanner`:

```powershell
.venv/Scripts/python.exe -m pytest -q .setup/company-20261013/plan-review/test_stage_overlap_probe.py --junitxml=.setup/company-20261014/baseline/stage-overlap-probe.xml
```

Kết quả **4 failed, 5.78 giây**: đúng hai nhóm thiếu guard đã nêu trong plan;
chưa chứng minh bypass toàn bộ paper-ready. Raw log/XML ở
`.setup/company-20261014/baseline/`. Source snapshot trước sửa:
`.setup/company-20261014/baseline-source-hashes.json` (319 Python files).

Giới hạn: đây là nghiệm thu thiết kế; chưa sửa lỗi, chưa có funding authoritative,
runtime samples hay evidence lợi nhuận mới. Bước tiếp: W02, W03a, W05a song song.

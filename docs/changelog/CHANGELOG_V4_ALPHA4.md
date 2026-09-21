# Changelog v4.0.0-alpha.4 — Portfolio Risk Budget + Exit Policy Lab

## Kết quả chính

- Paper account giới hạn tổng loss-at-stop của mọi vị thế đang mở, mặc định
  `4% balance`, và giới hạn cùng hướng LONG/SHORT mặc định `3% balance`.
- Nếu phần risk còn lại nhỏ hơn mức `1%/lệnh`, position mới được thu nhỏ.
  Nếu đã hết risk, tracker vẫn theo dõi outcome nhưng account ghi
  `BLOCKED_PORTFOLIO_RISK` và không cộng position vào equity/margin.
- Các fill cùng timestamp được cấp risk theo `setup_score` cao trước; không
  phụ thuộc thứ tự UUID ngẫu nhiên.
- Dashboard và terminal hiển thị risk đang mở, trần tổng/cùng hướng, số lệnh
  đã thu nhỏ và số lệnh bị chặn.

## Exit Policy Lab (research-only)

`learning/exit_policy_lab.py` replay một tập candidate cố định để kiểm định:

- TP gần hơn theo R;
- partial TP sớm/muộn;
- dời hòa vốn;
- time-stop.

Candidate được chọn chỉ trên đoạn `research` cũ hơn. Một purge gap bằng toàn
bộ label horizon ngăn outcome research chồng vào đoạn `holdout`; sau khi chọn
xong mới mở kết quả holdout của đúng candidate đó. Báo cáo tính net-R sau
fee, slippage và funding, profit factor cùng drawdown danh mục theo timestamp.

Lab **không tự sửa TP/SL**, không promote policy và không đặt lệnh. Trạng thái
`candidate_ready` chỉ có nghĩa candidate đủ điều kiện để paper-validate tiếp.

```powershell
python learning_cli.py policy-lab
python learning_cli.py policy-lab --latest
```

Daily learning job tự chạy lab sau báo cáo outcome. Replay đã hoàn tất được
cache theo `policy_version`, nên các ngày sau chỉ tính sample mới; `DATA_GAP`
vẫn được phép tính lại sau khi backfill dữ liệu.

## Cấu hình mới

```dotenv
PAPER_ACCOUNT_MAX_TOTAL_OPEN_RISK_PCT=4
PAPER_ACCOUNT_MAX_SAME_SIDE_OPEN_RISK_PCT=3

EXIT_POLICY_LAB_ENABLED=true
EXIT_POLICY_LAB_VERSION=exit-lab-v1
EXIT_POLICY_LAB_RESEARCH_FRACTION=0.70
EXIT_POLICY_LAB_MIN_TOTAL_FILLED=100
EXIT_POLICY_LAB_MIN_RESEARCH_FILLED=60
EXIT_POLICY_LAB_MIN_HOLDOUT_FILLED=30
EXIT_POLICY_LAB_MIN_HOLDOUT_IMPROVEMENT_R=0.05
EXIT_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR=1.0
EXIT_POLICY_LAB_MAX_DRAWDOWN_WORSENING_R=0.50
```

Khi thay danh sách/giá trị candidate trong code, phải tăng
`EXIT_POLICY_LAB_VERSION` để không dùng lại cache của thí nghiệm cũ.


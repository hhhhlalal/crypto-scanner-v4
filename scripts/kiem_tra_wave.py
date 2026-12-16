"""Đối chiếu Entry Policy Lab với hàm khớp theo nến WAVE trên SQLite tạm.

Chạy trong môi trường đã cài phụ thuộc, từ thư mục bất kỳ.
    python scripts/kiem_tra_wave.py
Chỉ dùng 16 tình huống tự tạo, không cần learning.db hay kết nối sàn.
Mã thoát 1 báo phát hiện sai lệch. Mã 0 cho biết các ca này đã khớp.
Kiểm tra tính nhất quán của hai đường mô phỏng. Không ước tính lợi nhuận.
"""
from __future__ import annotations

import itertools
import math
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

T0 = 1735689600000
IV = 900_000
N = 48
SYMBOL = "TEST/USDT"


def path_for(side, result):
    sign = 1 if side == "LONG" else -1

    def bar(i, o, high, low, close):
        left, right = sorted((100 + sign * low, 100 + sign * high))
        return dict(event_time_ms=T0 + i * IV, open=100 + sign * o,
                    low=left, high=right, close=100 + sign * close, volume=10.)

    # Chỉ nến đầu chạm vùng rồi đóng xác nhận. Nến sau không quay lại vùng.
    path = [bar(0, -.1, .1, -.2, 0.)]
    if result == "TP1":
        path.append(bar(1, .4, .9, .3, .85))
        path.extend(bar(i, .85, 1.9, .75, 1.5) for i in range(2, N))
    else:
        path.extend(bar(i, -.5, -.4, -1.3, -1.) for i in range(1, N))
    return path


def summary(row):
    import pandas as pd
    value = row["fill_time_ms"]
    return (row["plan_status"], None if pd.isna(value) else int(value),
            round(float(row["plan_r_multiple"]), 8))


def run_case(dbfile, side, result, delay, spread):
    import pandas as pd
    from learning.tracking.candle_evaluation import cost_r
    from learning.tracking.helpers import _policy_for_trade
    from learning.labs.entry_policy import EntryPolicyLab
    from learning.evaluation.outcome_analyzer import enrich_plan_outcomes
    from learning.store import LearningStore
    from learning.tracking.trade_lifecycle import simulate_retest_plan

    store = LearningStore(str(dbfile))
    try:
        policy = dict(require_retest_confirmation=1, entry_expiry_bars=8,
                      confirmation_max_bars=2, partial_tp_r=.8,
                      partial_tp_fraction=.5, break_even_trigger_r=1.,
                      time_stop_bars=12, time_stop_min_mfe_r=.3)
        params = SimpleNamespace(strategy_version="wave-test", fee_bps_per_side=5.,
                                 slippage_bps_per_side=2., funding_bps_per_8h=0.)
        lifecycle = SimpleNamespace(policy_version="confirmed-partial-v1", **policy)
        lab = EntryPolicyLab(store, learning_config=params, lifecycle=lifecycle)
        sign = 1 if side == "LONG" else -1
        data = dict(paper_trade_id="sample", strategy_type="WAVE", exchange="binance",
                    symbol=SYMBOL, timeframe="15m", strategy_version=params.strategy_version,
                    policy_version=lifecycle.policy_version, signal_time_ms=T0,
                    signal_decided_at_ms=T0 + delay, fill_eligible_at_ms=T0 + delay,
                    tracking_horizon_bars=N, created_at_ms=T0 + delay,
                    updated_at_ms=T0 + N * IV, side=side, entry_low=99.9, entry_high=100.1,
                    planned_entry=100., stop_loss=100. - sign, take_profit_1=100. + sign * 1.4,
                    spread_bps_at_signal=spread, decision_spread_bps=spread,
                    decision_snapshot_version=1, exit_policy_version="partial-exit-v1", **policy)
        bars = path_for(side, result)
        frame = pd.DataFrame(bars)
        frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
        store.append_bars("binance", SYMBOL, "15m", frame)
        direct = simulate_retest_plan(data, bars, interval_ms=IV, policy=_policy_for_trade(data))
        expected = "NO_FILL_EXPIRED" if delay else result
        if direct["plan_status"] != expected:
            raise RuntimeError(f"Thay đổi đường mô phỏng gốc. Cần xem lại ca {expected}")
        data.update(status=direct["plan_status"], fill_time_ms=direct["fill_time_ms"],
                    gross_r=direct["plan_r_multiple"], exit_time_ms=direct["outcome_time_ms"],
                    partial_time_ms=direct["partial_time_ms"],
                    actual_entry_price=direct["actual_entry_price"])
        with store._connect() as conn:
            fields = ", ".join(data)
            values = ", ".join("?" for _ in data)
            conn.execute(f"INSERT INTO paper_trades ({fields}) VALUES ({values})", tuple(data.values()))
            original = conn.execute("SELECT * FROM paper_trades").fetchone()
        tracker = SimpleNamespace(store=store, cost_model=lab.cost)
        costs = cost_r(tracker, original, dict(direct, partial_fraction_used=.5), bars, IV)
        plans = store.load_paper_trade_plans(strategy_version=params.strategy_version,
                                             policy_version=lifecycle.policy_version,
                                             terminal_only=True)
        cache = lab._bar_cache(plans)
        replay, stats = lab._replay(plans, lab.baseline_policy(), cache)
        if len(replay) != 1 or stats["bar_coverage"] != 1:
            raise RuntimeError("Thiếu dữ liệu giả lập để đối chiếu")
        lab_row = replay.iloc[0]
        issues = []
        if summary(direct) != summary(lab_row):
            issues.append("time")
            # Chỉ bổ sung trường trong bộ nhớ để cô lập nguyên nhân.
            restored = plans.assign(strategy_type="WAVE", fill_eligible_at_ms=T0 + delay)
            after, _ = lab._replay(restored, lab.baseline_policy(), cache)
            if summary(after.iloc[0]) != summary(direct):
                issues.append("still_different")
        elif direct["fill_time_ms"] is not None:
            enriched = enrich_plan_outcomes(replay, lab.cost).iloc[0]
            if not math.isclose(costs["cost_r"], float(enriched["cost_r"]), abs_tol=1e-8):
                issues.append("cost")
            if bool(enriched["partial_taken"]) != (direct["partial_time_ms"] is not None):
                issues.append("partial")
        line = f"{side:<5} {result:<3} {delay // 1000:>3}s {spread:2}bp"
        line += f"  {direct['plan_status']:<15} | {lab_row['plan_status']:<15}"
        if delay and pd.notna(lab_row["fill_time_ms"]):
            line += f"  fill=+{(int(lab_row['fill_time_ms'])-T0)//1000}s"
        if not delay and direct["fill_time_ms"] is not None and "time" not in issues:
            line += f"  cost R {costs['cost_r']:.2f} | {enriched['cost_r']:.2f}"
        print(line, " ".join(issues) or "OK")
        return issues
    finally:
        store.close()


def main():
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    if not (root / "learning" / "labs" / "entry_policy.py").is_file():
        raise SystemExit(f"Không thấy mã nguồn crypto-scanner-v4 tại {root}.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    os.environ["SCANNER_SKIP_DOTENV"] = "1"
    os.environ["PLAN_PARTIAL_REMAINDER_COSTS"] = "true"
    issues = Counter()
    scenarios = itertools.product(("LONG", "SHORT"), ("TP1", "SL"),
                                  ((0, 2), (0, 11), (706000, 11), (960000, 11)))
    print("WAVE | trực tiếp trước, phát lại sau | phí 5 bp mỗi chiều, trượt 2 bp, funding 0")
    with TemporaryDirectory(prefix="wave_compare_") as tmp:
        for index, (side, result, (delay, spread)) in enumerate(scenarios):
            issues.update(run_case(Path(tmp) / f"{index}.db", side, result, delay, spread))
    print("Số sai lệch theo loại (một ca có thể có nhiều loại)", dict(issues))
    if issues:
        print("time = lệch kết quả khớp, cost = lệch chi phí, partial = sai nhãn chốt một phần")
        print("Còn lệch sau khi khôi phục hai trường thời gian và chiến lược", issues["still_different"])
    else:
        print("Cả 16 ca đều khớp. Kết quả chỉ có giá trị với các ca đã kiểm tra.")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())

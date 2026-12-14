"""Giai đoạn B · bước 2: thu dữ liệu công khai theo nhiều lô liên tiếp bằng công cụ có sẵn.

Mỗi lô chạy `python -m portfolio_research capture` vào một thư mục riêng, rồi
`python -m ops.capture_quality` trên đúng thư mục đó. Lô không ghép với nhau: khoảng trống
giữa lô trước và lô sau được ghi vào `gaps.jsonl`, không được lấp. Mỗi lô dưới 3600 giây và
dưới `max_events` mặc định (50 000); lô chạm trần ghi `capture_event_budget_exhausted` và bị
quarantine, khi đó giảm `--batch-seconds`.

    python deploy/phase-b/capture_hour.py --run data/phase-b/hour-001 \
        --symbols BTC/USDT ETH/USDT --batches 6 --batch-seconds 600

Không dùng khóa API, không gửi lệnh, không đổi vốn paper. Không ghi đè thư mục đã có.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path


def _run(command, log):
    log.write(json.dumps({"at_ms": int(time.time() * 1000), "command": command}) + "\n")
    log.flush()
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", required=True, help="thư mục mới cho cả lượt thu")
    parser.add_argument("--symbols", nargs="+", default=["BTC/USDT", "ETH/USDT"])
    parser.add_argument("--batches", type=int, default=6)
    parser.add_argument("--batch-seconds", type=int, default=600)
    args = parser.parse_args(argv)
    if not 1 <= args.batch_seconds <= 3600 or args.batches < 1:
        parser.error("batch-seconds phải từ 1 đến 3600, batches ít nhất 1")
    run = Path(args.run)
    if run.exists():
        parser.error(f"{run} đã có; dùng thư mục mới")
    run.mkdir(parents=True)
    batches, gaps = [], []
    previous_end = None
    with open(run / "commands.jsonl", "a", encoding="utf-8") as log:
        for index in range(1, args.batches + 1):
            folder = run / f"batch-{index:03d}"
            capture = _run([sys.executable, "-m", "portfolio_research", "capture", "--symbols", *args.symbols,
                            "--seconds", str(args.batch_seconds), "--output", str(folder)], log)
            (run / f"batch-{index:03d}.capture.log").write_text(capture.stdout + capture.stderr, encoding="utf-8")
            quality = _run([sys.executable, "-m", "ops.capture_quality", str(folder)], log)
            (run / f"batch-{index:03d}.quality.json").write_text(quality.stdout, encoding="utf-8")
            try:
                receipt = json.loads((folder / "receipt.json").read_text(encoding="utf-8"))
                if not isinstance(receipt, dict):
                    receipt = {}
            except (OSError, ValueError):
                receipt = {}
            try:
                report = json.loads(quality.stdout)
                if not isinstance(report, dict) or not isinstance(report.get("blocking_reasons"), list):
                    raise ValueError("invalid quality report")
            except ValueError:
                report = {"status": "unreadable", "blocking_reasons": ["invalid_quality_report"]}
            reasons = list(report["blocking_reasons"])
            if capture.returncode:
                reasons.append("capture_process_failed")
            if quality.returncode:
                reasons.append("quality_process_failed")
            start, end = receipt.get("received_start_ms"), receipt.get("received_end_ms")
            if type(start) is not int or type(end) is not int or not 0 < start <= end:
                reasons.append("invalid_receipt_window")
                start, end = None, None
            quotes = receipt.get("quotes")
            if type(quotes) is not int or quotes <= 0:
                reasons.append("no_valid_quotes")
                quotes = 0
            status = report.get("status")
            if status != "replay_input_only" and not reasons:
                reasons.append("invalid_quality_status")
            if previous_end is not None and start is not None:
                gap = {"after": f"batch-{index - 1:03d}", "before": f"batch-{index:03d}",
                       "gap_ms": start - previous_end}
                gaps.append(gap)
            previous_end = end
            batches.append({"batch": folder.name, "capture_exit": capture.returncode,
                            "quality_exit": quality.returncode, "status": "quarantine" if reasons else status,
                            "cohort_hash": report.get("cohort_hash"),
                            "quotes": quotes, "opportunities": receipt.get("opportunities"),
                            "received_start_ms": start, "received_end_ms": end,
                            "blocking_reasons": reasons})
            print(json.dumps(batches[-1], ensure_ascii=False), flush=True)
    with open(run / "gaps.jsonl", "w", encoding="utf-8") as handle:
        for gap in gaps:
            handle.write(json.dumps(gap) + "\n")
    accepted = [row["batch"] for row in batches if row["status"] == "replay_input_only"]
    summary = {"run": str(run), "symbols": args.symbols, "batches": batches, "gaps": gaps,
               "continuous_session": False, "eligible_for_economic_evidence": False,
               "replay_input_only": accepted, "quarantined": len(batches) - len(accepted),
               "quotes": sum(row["quotes"] or 0 for row in batches)}
    (run / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("run", "replay_input_only", "quarantined", "quotes")},
                     ensure_ascii=False))
    return 0 if len(accepted) == len(batches) else 1


if __name__ == "__main__":
    sys.exit(main())

"""Giai đoạn B · bước 3 (phần mức vốn): phát lại từng lô đã đóng băng ở 2, 10, 50, 100 USDT.

Dùng `learning.capital_efficiency.capital_efficiency_report`: cùng sự kiện, cùng thời điểm,
cùng chiến lược và điều kiện khớp; chỉ số dư ban đầu thay đổi, mỗi mức có sổ SQLite riêng.
Chỉ nhận lô mà `ops.capture_quality` báo `replay_input_only`; lô quarantine bị bỏ qua và
ghi lý do. Không ghép lô, không đổi phí, trượt giá, funding, đòn bẩy hay giới hạn rủi ro.

    python deploy/phase-b/capital_levels.py --run data/phase-b/hour-001 --output data/phase-b/levels-001
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

LEVELS = (2.0, 10.0, 50.0, 100.0)


def _quality(folder: Path) -> dict:
    result = subprocess.run([sys.executable, "-m", "ops.capture_quality", str(folder)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return json.loads(result.stdout)
    except ValueError:
        return {"status": "unreadable", "blocking_reasons": [result.stderr.strip()[-300:]]}


def replay_batch(cohort: Path, output: Path, levels=LEVELS) -> dict:
    from learning.capital_efficiency import capital_efficiency_report
    from learning.research_cohort import load_cohort

    manifest, events = load_cohort(cohort)
    report = capital_efficiency_report(events, manifest["contract"], levels, output_directory=output)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", required=True, help="thư mục do capture_hour.py tạo")
    parser.add_argument("--output", required=True, help="thư mục mới cho kết quả phát lại")
    parser.add_argument("--levels", nargs="+", type=float, default=list(LEVELS))
    args = parser.parse_args(argv)
    output = Path(args.output)
    if output.exists():
        parser.error(f"{output} đã có; dùng thư mục mới")
    output.mkdir(parents=True)
    rows = []
    for batch in sorted(Path(args.run).glob("batch-*")):
        if not batch.is_dir():
            continue
        quality = _quality(batch)
        if quality.get("status") != "replay_input_only":
            rows.append({"batch": batch.name, "replayed": False, "status": quality.get("status"),
                         "blocking_reasons": quality.get("blocking_reasons", [])})
            continue
        report = replay_batch(batch / "cohort", output / batch.name, args.levels)
        (output / f"{batch.name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str)
                                                    + "\n", encoding="utf-8")
        rows.append({"batch": batch.name, "replayed": True, "reconciled": report.get("reconciled"),
                     "levels": [row["capital_usdt"] for row in report["levels"]]})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    summary = {"run": args.run, "levels": args.levels, "batches": rows,
               "replayed": sum(row["replayed"] for row in rows),
               "all_reconciled": all(row.get("reconciled") for row in rows if row["replayed"])}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["replayed"] and summary["all_reconciled"] else 1


if __name__ == "__main__":
    sys.exit(main())

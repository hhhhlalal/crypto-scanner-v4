"""Giai đoạn B · bước 3 (phần mức vốn): phát lại từng lô đã đóng băng ở 2, 10, 50, 100 USDT.

Dùng `learning.capital_efficiency.capital_efficiency_report`: cùng sự kiện, cùng thời điểm,
cùng chiến lược và điều kiện khớp; chỉ số dư ban đầu thay đổi, mỗi mức có sổ SQLite riêng.
Chỉ nhận lô mà `ops.capture_quality` báo `replay_input_only`; lô quarantine bị bỏ qua và
ghi lý do. Không ghép lô, không đổi phí, trượt giá, funding, đòn bẩy hay giới hạn rủi ro.

    python deploy/phase-b/capital_levels.py --run data/phase-b/hour-001 --output data/phase-b/levels-001 --expected-batches 6
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    # Python adds the script's directory, not the checkout root, for file invocation.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

LEVELS = (2.0, 10.0, 50.0, 100.0)


def _quality(folder: Path) -> dict:
    result = subprocess.run([sys.executable, "-m", "ops.capture_quality", str(folder)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        report = json.loads(result.stdout)
        if not isinstance(report, dict) or not isinstance(report.get("blocking_reasons"), list):
            raise ValueError("invalid quality report")
    except ValueError:
        return {"status": "unreadable", "blocking_reasons": ["invalid_quality_report"]}
    if result.returncode or report["blocking_reasons"]:
        report["status"] = "quarantine"
        if result.returncode:
            report["blocking_reasons"].append("quality_process_failed")
    return report


def _registered_batches(run, expected):
    """Require a successful, ordered capture record for every requested batch."""
    try:
        summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        batches = summary["batches"]
        if not isinstance(batches, list) or len(batches) != expected:
            return {}
        verified = {}
        for index, row in enumerate(batches, start=1):
            name = f"batch-{index:03d}"
            if (row["batch"] == name and row["status"] == "replay_input_only"
                    and row["blocking_reasons"] == [] and row["capture_exit"] == row["quality_exit"] == 0
                    and isinstance(row["cohort_hash"], str) and row["cohort_hash"]):
                verified[name] = row["cohort_hash"]
        return verified
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def replay_batch(cohort: Path, output: Path, levels=LEVELS) -> dict:
    from learning.research.capital_efficiency import capital_efficiency_report
    from learning.research.cohort import load_cohort

    manifest, events = load_cohort(cohort)
    report = capital_efficiency_report(events, manifest["contract"], levels, output_directory=output)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", required=True, help="thư mục do capture_hour.py tạo")
    parser.add_argument("--output", required=True, help="thư mục mới cho kết quả phát lại")
    parser.add_argument("--levels", nargs="+", type=float, default=list(LEVELS))
    parser.add_argument("--expected-batches", type=int,
                        help="Yêu cầu đủ số lô đã thu và đối soát. Bỏ qua tùy chọn này để chẩn đoán từng lô.")
    args = parser.parse_args(argv)
    if any(not math.isfinite(level) or level <= 0 for level in args.levels):
        parser.error("levels phải là số hữu hạn dương")
    expected = args.expected_batches
    if expected is not None and expected < 1:
        parser.error("expected-batches phải lớn hơn 0")
    output = Path(args.output)
    if output.exists():
        parser.error(f"{output} đã có; dùng thư mục mới")
    output.mkdir(parents=True)
    rows, reasons = [], []
    run = Path(args.run)
    batches = sorted(path for path in run.glob("batch-*") if path.is_dir())
    registered = _registered_batches(run, expected) if expected is not None else {}
    if expected is not None:
        if len(registered) != expected:
            reasons.append("incomplete_capture_summary")
        if {batch.name for batch in batches} != set(registered):
            reasons.append("batch_set_mismatch")
    for batch in batches:
        quality = _quality(batch)
        if expected is not None and (batch.name not in registered
                                     or registered[batch.name] != quality.get("cohort_hash")):
            quality = {"status": "quarantine", "blocking_reasons": [
                *quality.get("blocking_reasons", []), "unverified_capture_identity"]}
        if quality.get("status") != "replay_input_only":
            rows.append({"batch": batch.name, "replayed": False, "status": quality.get("status"),
                         "blocking_reasons": quality.get("blocking_reasons", [])})
            continue
        report = replay_batch(batch / "cohort", output / batch.name, args.levels)
        (output / f"{batch.name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str)
                                                    + "\n", encoding="utf-8")
        levels = [row["capital_usdt"] for row in report["levels"]]
        rows.append({"batch": batch.name, "replayed": True, "levels": levels,
                     "reconciled": report.get("reconciled") is True and levels == sorted(set(args.levels))})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    replayed = [row for row in rows if row["replayed"]]
    reconciled = bool(replayed) and all(row["reconciled"] for row in replayed)
    if not replayed or len(replayed) != len(rows):
        reasons.append("missing_or_quarantined_batches")
    if not reconciled:
        reasons.append("reconciliation_not_confirmed")
    summary = {"run": args.run, "levels": args.levels, "batches": rows,
               "replayed": len(replayed), "all_reconciled": reconciled,
               "expected_batches": expected, "all_batches_verified": expected is not None and not reasons,
               "blocking_reasons": reasons, "continuous_session": False,
               "eligible_for_economic_evidence": False}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return int(not (reconciled if expected is None else summary["all_batches_verified"]))


if __name__ == "__main__":
    sys.exit(main())

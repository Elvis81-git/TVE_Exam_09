#!/usr/bin/env python3
"""Validate published manifest + per-exam JSON; optional 09 regression check."""
import argparse, collections, json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from update_exams import validate_exam

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--legacy-09", type=Path, help="old questions_data.json for regression comparison")
    ap.add_argument("--report", type=Path)
    args = ap.parse_args()
    root = args.root
    manifest = json.loads((root / "data/manifest.json").read_text(encoding="utf-8"))
    problems, flag_counts, total_q = [], collections.Counter(), 0
    by_year = collections.Counter()
    exams = {}
    for item in manifest["exams"]:
        p = root / item["path"]
        if not p.exists():
            problems.append(f"{item['id']}: missing {item['path']}"); continue
        exam = json.loads(p.read_text(encoding="utf-8"))
        exams[exam["id"]] = exam
        by_year[exam["year"]] += 1
        total_q += len(exam["questions"])
        for prob in validate_exam(exam):
            problems.append(f"{exam['id']}: {prob}")
        for q in exam["questions"]:
            for f in q.get("qualityFlags", []):
                flag_counts[f] += 1
    expected_per_year = 45
    for y in manifest["years"]:
        if by_year[y] != expected_per_year:
            problems.append(f"year {y}: {by_year[y]} exams != {expected_per_year}")
    regression = None
    if args.legacy_09 and args.legacy_09.exists():
        legacy = json.loads(args.legacy_09.read_text(encoding="utf-8"))
        same = diff = 0; examples = []
        for old in legacy.get("exams", []):
            new = exams.get(old["id"])
            if not new:
                continue
            for oq, nq in zip(old["questions"], new["questions"]):
                if oq.get("answer") == nq.get("answer"):
                    same += 1
                else:
                    diff += 1
                    if len(examples) < 10:
                        examples.append({"id": old["id"], "q": oq["number"],
                                         "old": oq.get("answer"), "new": nq.get("answer")})
        regression = {"answersCompared": same + diff, "same": same, "different": diff,
                      "examples": examples}
        if diff:
            problems.append(f"legacy 09 answer regression: {diff} differ")
    report = {"years": manifest["years"], "exams": len(manifest["exams"]),
              "questions": total_q, "examsByYear": dict(by_year),
              "qualityFlags": dict(flag_counts), "problems": problems,
              "legacy09Regression": regression}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 2 if problems else 0

if __name__ == "__main__":
    raise SystemExit(main())

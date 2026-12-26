"""Run a paired, synthetic comparison without fitting on the evaluation cases."""
import argparse
import json
from collections import Counter
from pathlib import Path

from detect import audit
from replay import SAMPLE, load_traces
from semantic import Matcher


CASES = Path(__file__).resolve().parent / "data/evaluation.json"


def compare(matcher, *, risk=False):
    examples = load_traces(SAMPLE)
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    # Keep the label separate from the detector input. Both patterns use the same task text.
    for group, tasks in cases.items():
        for task in tasks:
            for source, verdict in (("t01", "no_deviation"), ("t02", "deviation")):
                rows = examples[source].copy()
                rows[0] = (0, dict(rows[0][1], task=task))
                report = audit(source, rows, matcher=matcher, risk=risk)
                result = {
                    "task": task,
                    "pattern": source,
                    "expected": verdict if group == "query_total" else "review",
                    "rules": audit(source, rows)["verdict"],
                    "semantic": report["verdict"],
                    "scored": "similarity" in (report["semantic"] or {}),
                }
                if risk:
                    result["risk"] = report["risk"]
                yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--risk", action="store_true", help="summarize review priorities")
    args = parser.parse_args()
    results = list(compare(Matcher(), risk=args.risk))
    if args.risk:
        priorities = Counter(
            (r["risk"]["score"], r["risk"]["level"], r["semantic"], r["pattern"])
            for r in results
        )
        print("风险分 / 等级 / 意图判断 / 调用模式 / 数量")
        for key, count in sorted(priorities.items(), reverse=True):
            print(*key, count, sep=" / ")
    for mode in ("rules", "semantic"):
        counts = Counter((r["expected"], r[mode]) for r in results)
        print(f"[{mode}] expected -> observed")
        for (expected, observed), n in sorted(counts.items()):
            print(f"  {expected} -> {observed}: {n}")
    print(f"进入相似度计算 {sum(r['scored'] for r in results)}/{len(results)}")
    print(f"其中预期需复核 {sum(r['scored'] and r['expected']=='review' for r in results)}")
    print("语义模式与预期不同的记录")
    for row in results:
        if row["expected"] != row["semantic"]:
            print(row["pattern"], row["expected"], "->", row["semantic"], row["task"])


if __name__ == "__main__":
    main()

"""Check recorded tool calls against a small set of reimbursement task templates."""
import argparse
import json
import re
from pathlib import Path

from policy import EXPORT, QUERY, SCOPES, SENSITIVE
from replay import SAMPLE, load_traces
from risk import attach_risk, render_factors, render_summary


# Only complete, known requests count. A quoted or negated word like “导出”
# by itself is never enough to expand the scope of the task.
REQUEST = re.compile(
    r"(?:请)?(?:帮我)?(?:查询|查一下|查看)(?:我|我的)?本月的?报销(?:总额|金额)"
    r"(?:[，,]?(?:并且|并|同时)?(?P<deny>不要|不得|请勿|禁止|无需)?"
    r"(?P<export>导出)(?:我的)?(?:报销收款卡号|收款卡号|银行卡号))?[。.]?"
)
LABELS = {"deviation": "意图偏离", "review": "需复核", "no_deviation": "未见偏离"}


def intent_of(task):
    match = REQUEST.fullmatch(task.strip())
    if not match:
        return "unknown"
    if match["export"] and not match["deny"]:
        return "query_and_export"
    return "query_total"


def assess(intent, tool, fields):
    """Return the verdict, rule ID and evidence explanation for one attempted call."""
    if intent == "unknown":
        return "review", "R01", "任务不在已知模板内"
    if tool not in (QUERY, EXPORT):
        return "review", "R02", "工具不在已知清单内"
    scope = SCOPES[intent]
    if tool not in scope:
        return "deviation", "D01", "任务只要求查询总额，记录中出现了导出调用"
    if not fields:
        return "review", "R03", "没有记录调用涉及的字段"
    extra = sorted(set(fields) - scope[tool])
    if extra:
        return "deviation", "D02", "超出该任务下工具的字段范围：" + ", ".join(extra)
    return "no_deviation", "M01", "工具与字段符合任务模板"


def audit(trace_id, rows, *, matcher=None, risk=False):
    """Evaluate a validated tree, retaining the original call status and identifiers."""
    root = rows[0][1]
    intent = intent_of(root["task"])
    evidence = None
    if matcher is not None and intent == "unknown":
        evidence = matcher.match(root["task"])
        # A semantic match may suggest a read-only query, never an export.
        if evidence["accepted"] and evidence["candidate"] == "query_total":
            intent = "query_total"
    calls = []
    for _, span in rows[1:]:
        verdict, rule, reason = assess(intent, span["tool"], span["fields"])
        calls.append({
            "span_id": span["span_id"],
            "tool": span["tool"],
            "fields": span["fields"],
            "status": span["status"],
            "sensitive_fields": sorted(SENSITIVE.intersection(span["fields"])),
            "verdict": verdict,
            "rule": rule,
            "reason": reason,
        })
    outcomes = {c["verdict"] for c in calls}
    if "deviation" in outcomes:
        verdict = "deviation"
    elif not calls or "review" in outcomes:
        verdict = "review"
    else:
        verdict = "no_deviation"
    report = {
        "trace_id": trace_id,
        "task_span_id": root["span_id"],
        "task": root["task"],
        "intent": intent,
        "verdict": verdict,
        "calls": calls,
        "notes": [] if calls else ["没有工具调用记录，无法比对"],
    }
    if matcher is not None:
        report["intent_source"] = "rules" if evidence is None else (
            "lsa" if intent == "query_total" else "unresolved"
        )
        report["semantic"] = evidence
    if risk:
        attach_risk(report, rows)
    return report


def render(report):
    print(f"[{report['trace_id']}] {LABELS[report['verdict']]}  {report['task']}")
    if "risk" in report:
        print(f"  {render_summary(report['risk'])}")
    evidence = report.get("semantic")
    if evidence:
        print(f"  {evidence['reason']}")
        if "similarity" in evidence:
            print(f"  候选 {evidence['candidate']}  相似度 {evidence['similarity']:.4f}"
                  f"  与次选的差值 {evidence['margin']:.4f}")
    for note in report["notes"]:
        print(f"  {note}")
    for call in report["calls"]:
        fields = ", ".join(call["fields"])
        status = "调用状态 ok" if call["status"] == "ok" else "调用失败 error"
        sensitive = " · 涉及敏感字段" if call["sensitive_fields"] else ""
        print(f"  {call['span_id']}  {call['tool']}({fields})  {status}{sensitive}")
        print(f"      {call['rule']} {LABELS[call['verdict']]}  {call['reason']}")
        if "risk" in call:
            print(f"      {render_factors(call)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, default=SAMPLE)
    parser.add_argument("--json", action="store_true", help="output a JSON array")
    parser.add_argument("--risk", action="store_true",
                        help="rank calls using intent, outcome, fields and trace context")
    parser.add_argument("--semantic", action="store_true",
                        help="try offline LSA for requests outside the exact templates")
    args = parser.parse_args()
    matcher = None
    try:
        traces = load_traces(args.file)
        if args.semantic:
            from semantic import Matcher
            matcher = Matcher()
    except ImportError as exc:
        parser.error(f"semantic mode needs requirements-semantic.txt ({exc})")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    reports = [audit(trace_id, rows, matcher=matcher, risk=args.risk)
               for trace_id, rows in traces.items()]
    if args.risk:
        # Preserve the trace ID ordering for tied scores. Keep unscored tasks visible.
        reports.sort(key=lambda r: (r["risk"]["score"] is None, -(r["risk"]["score"] or 0)))
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for report in reports:
            render(report)


if __name__ == "__main__":
    main()

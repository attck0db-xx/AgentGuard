"""Rank recorded calls. No authorization or data-transfer inference is made."""
from bisect import bisect_left
from collections import defaultdict

from policy import EXPORT, HIGH, MEDIUM, POINTS, POLICY_VERSION, QUERY
from replay import interval


LEVEL_NAMES = {"low": "低", "medium": "中", "high": "高", "unscored": "证据不足"}


def level(score):
    if score is None:
        return "unscored"
    if score >= HIGH:
        return "high"
    return "medium" if score >= MEDIUM else "low"


def _factor(rule, reason, **evidence):
    return {"rule": rule, "points": POINTS[rule], "reason": reason, **evidence}


def _read_index(calls):
    """Index successful reads locally to one trace, parent and sensitive field."""
    reads = defaultdict(list)
    for call in calls:
        if call["tool"] == QUERY and call["status"] == "ok":
            start, end = interval(call)
            for field in call["sensitive_fields"]:
                reads[call["parent_span_id"], field].append(
                    (end, start, call["span_id"])
                )
    for items in reads.values():
        items.sort()
    return reads


def _preceding_read(call, reads):
    # A read ending at export start is eligible only if it started earlier.
    # Do not manufacture an order for simultaneous zero-duration spans.
    start, _ = interval(call)
    candidates = []
    for field in call["sensitive_fields"]:
        items = reads.get((call["parent_span_id"], field), ())
        index = bisect_left(items, (start, start))
        if index:
            candidates.append((items[index - 1], field))
    return max(candidates, default=None)


def _score_call(call, ancestor, reads):
    factors = [_factor(call["rule"], call["reason"])]
    sensitive = call["sensitive_fields"]
    export = call["tool"] == EXPORT
    if sensitive:
        factors.append(_factor("S01", "涉及敏感字段", fields=sensitive))
    concern = call["verdict"] == "deviation" or (
        call["verdict"] == "review" and (export or bool(sensitive))
    )
    if concern and call["status"] == "ok":
        reason = ("偏离任务范围的调用返回成功" if call["verdict"] == "deviation"
                  else "需要复核的导出或敏感字段调用返回成功")
        factors.append(_factor("X01", reason))
    if export:
        if ancestor is not None:
            factors.append(_factor("C01", "导出嵌套在查询调用下", related_span_id=ancestor))
        prior = _preceding_read(call, reads)
        if prior:
            (end, _, source), field = prior
            gap = interval(call)[0] - end
            if "start_us" in call:
                gap = gap / 1000 if gap % 1000 else gap // 1000
            factors.append(_factor(
                "C02", "同一父节点下，较早完成的查询也记录了该敏感字段",
                related_span_id=source, field=field, gap_ms=gap,
            ))
    score = sum(factor["points"] for factor in factors)
    return {"score": score, "level": level(score), "factors": factors}


def attach_risk(report, rows):
    """Add evidence to a fresh audit report without modifying the input spans."""
    spans = {span["span_id"]: span for _, span in rows}
    calls = report["calls"]
    for call in calls:
        span = spans[call["span_id"]]
        for key in ("parent_span_id", "start_ms", "end_ms"):
            call[key] = span[key]
        if "start_us" in span:
            call["start_us"], call["end_us"] = interval(span)

    reads = _read_index(calls)
    # replay.reconstruct emits every parent before its children.
    nearest_query = {report["task_span_id"]: None}
    for call in calls:
        ancestor = nearest_query[call["parent_span_id"]]
        sid = call["span_id"]
        nearest_query[sid] = sid if call["tool"] == QUERY else ancestor
        call["risk"] = _score_call(call, ancestor, reads)

    peak = max((c["risk"]["score"] for c in calls), default=None)
    report["risk"] = {
        "policy_version": POLICY_VERSION,
        "score": peak,
        "level": level(peak),
        "peak_span_ids": [c["span_id"] for c in calls if peak and c["risk"]["score"] == peak],
    }


def render_summary(risk):
    if risk["score"] is None:
        return "无工具记录，暂不评分"
    summary = f"风险 {LEVEL_NAMES[risk['level']]} · {risk['score']}/100"
    if risk["peak_span_ids"]:
        summary += " · 最高分节点 " + ", ".join(risk["peak_span_ids"])
    return summary


def render_factors(call):
    parts = []
    for factor in call["risk"]["factors"]:
        reason = factor["reason"]
        if "related_span_id" in factor:
            reason += f"（关联 {factor['related_span_id']}）"
        if factor["rule"] == "C02":
            reason += f" {factor['field']}，相隔 {factor['gap_ms']} ms"
        if factor["rule"] == call["rule"]:
            reason = ""  # the detector already printed the base rule
        parts.append(f"{factor['rule']} +{factor['points']} {reason}".rstrip())
    return f"{call['risk']['score']} 分  " + " · ".join(parts)

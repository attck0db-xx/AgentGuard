"""Reconstruct synthetic, synchronous AgentGuard traces from local JSON Lines."""
import argparse
import json
from collections import defaultdict
from pathlib import Path


SAMPLE = Path(__file__).resolve().parent / "examples/reimbursement.jsonl"


def _unique_object(pairs):
    # Silently keeping the last duplicate key could change the audit evidence.
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non-standard JSON number")


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def validate(span):
    """Check only the v0.1 data format. No semantic risk labels are inferred."""
    if not isinstance(span, dict) or not all(_text(span.get(k)) for k in ("trace_id", "span_id")):
        raise ValueError("expected an object with trace_id and span_id")
    start, end = span.get("start_ms"), span.get("end_ms")
    if type(start) is not int or type(end) is not int or not 0 <= start <= end:
        raise ValueError("invalid time range")
    if span.get("kind") == "task":
        if span.get("parent_span_id", "") is not None or not _text(span.get("task")):
            raise ValueError("task requires a null parent and task text")
    elif span.get("kind") == "tool":
        if not _text(span.get("parent_span_id")) or not _text(span.get("tool")):
            raise ValueError("tool requires a parent ID and tool name")
        fields = span.get("fields")
        if not isinstance(fields, list) or not all(map(_text, fields)):
            raise ValueError("fields must be a list of field names")
        if span.get("status") not in ("ok", "error"):
            raise ValueError("invalid tool status")
    else:
        raise ValueError("unknown span kind")


def reconstruct(lines):
    """Return trace_id -> [(depth, span), ...] in deterministic tree order."""
    groups = defaultdict(dict)
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            span = json.loads(
                line, object_pairs_hook=_unique_object, parse_constant=_reject_constant
            )
            validate(span)
            group = groups[span["trace_id"]]
            if span["span_id"] in group:
                raise ValueError("duplicate span_id within trace")
            group[span["span_id"]] = span
        except RecursionError as exc:
            raise ValueError(f"line {number}: JSON nesting too deep") from exc
        except ValueError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not groups:
        raise ValueError("no spans")

    result = {}
    for trace_id, group in sorted(groups.items()):
        children = defaultdict(list)
        for span in group.values():
            parent = span["parent_span_id"]
            if parent is not None:
                if parent not in group:
                    raise ValueError(f"{trace_id}: missing parent")
                owner = group[parent]
                if span["start_ms"] < owner["start_ms"] or span["end_ms"] > owner["end_ms"]:
                    raise ValueError(f"{trace_id}: child outside parent time range")
            children[parent].append(span)
        if len(children[None]) != 1:
            raise ValueError(f"{trace_id}: expected one root task")

        # A single-parent cycle cannot be reached from the root.
        rows = []
        pending = [(0, children[None][0])]
        while pending:
            depth, span = pending.pop()
            rows.append((depth, span))
            siblings = children[span["span_id"]]
            siblings.sort(key=lambda item: (item["start_ms"], item["span_id"]))
            pending.extend((depth + 1, child) for child in reversed(siblings))
        if len(rows) != len(group):
            raise ValueError(f"{trace_id}: parent cycle")
        result[trace_id] = rows
    return result


def load_traces(path):
    with path.open(encoding="utf-8") as source:
        return reconstruct(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?", default=SAMPLE)
    args = parser.parse_args()
    try:
        traces = load_traces(args.file)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for trace_id, rows in traces.items():
        print(f"[{trace_id}]")
        for depth, span in rows:
            if span["kind"] == "task":
                detail = span["task"]
            else:
                detail = f"{span['tool']}({', '.join(span['fields'])}) [{span['status']}]"
            print(f"{'  ' * depth}{span['span_id']}  {span['start_ms']:>3}–{span['end_ms']} ms  {detail}")


if __name__ == "__main__":
    main()

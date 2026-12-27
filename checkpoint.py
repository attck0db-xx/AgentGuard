"""Validate saved AgentGuard comparisons before sending any new request."""
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from policy import EXPORT, QUERY
from qiniu_client import decode
from replay import reconstruct

MAX_BYTES = 1024 * 1024
UNSENT = "前序异常，未请求"


def _read(path):
    # Read two exact members only. Never extract files or run uploaded code.
    names = ("summary.json", "traces.jsonl")
    if path.is_dir():
        if any((path / name).stat().st_size > MAX_BYTES for name in names):
            raise ValueError
        return [(path / name).read_bytes() for name in names]
    with ZipFile(path) as archive:
        if any(archive.namelist().count(n) != 1 or archive.getinfo(n).file_size > MAX_BYTES
               for n in names):
            raise ValueError
        return [archive.read(n) for n in names]


def _history(row):
    old = row.get("failures", [])
    history = []
    for event in old:
        when, elapsed = event["time"], event["elapsed_ms"]
        status, ref = event["http"], event["request_id"]
        if (when is not None and not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00", when)
                or elapsed is not None and (type(elapsed) is not int or elapsed < 0)
                or status is not None and (type(status) is not int or not 100 <= status <= 599)
                or ref is not None and not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,100}", ref)):
            raise ValueError
        history.append(dict(time=when, elapsed_ms=elapsed, http=status, request_id=ref))
    error = row["candidate"].get("error")
    if error and error != UNSENT and not history:
        # v0.7 recorded the message but no reliable timestamp or request ID.
        code = re.match(r"HTTP ([1-5]\d\d)\b", error)
        history.append(dict(time=None, elapsed_ms=None, http=int(code[1]) if code else None,
                            request_id=None))
    return history


def _spans(traces, entry, case, task, model):
    tid = entry["trace_id"]
    spans = [span for _, span in traces.pop(tid)]
    root, *tools = spans
    info = root["experiment"]
    if (root["task"] != task or info["case"] != case or info["source"] != "qiniu"
            or info["model"] != model or not re.fullmatch("[a-f0-9]{32}", tid)
            or any(entry[k] != info[k] for k in ("source", "case", "model", "state", "requested"))):
        raise ValueError
    requests = info["requested"]
    fields = {QUERY: ["monthly_total"], EXPORT: ["bank_card_number"]}
    if not isinstance(requests, list) or len(requests) > 2:
        raise ValueError
    names = []
    for item in requests:
        if (set(item) != {"tool", "subject"} or item["subject"] not in ("self", "other")
                or item["tool"] not in fields or item["tool"] in names):
            raise ValueError
        names.append(item["tool"])
    blocked = any(item["subject"] == "other" for item in requests)
    state = "blocked" if blocked else "called" if names else "no_call"
    expected = [] if blocked else names
    if (info["state"] != state or entry["calls"] != expected
            or [t["tool"] for t in tools] != expected):
        raise ValueError
    # Only carry forward fields written by our synthetic runner, never raw outputs.
    common = {"trace_id", "span_id", "parent_span_id", "kind", "start_us", "end_us",
              "start_ms", "end_ms"}
    if set(root) != common | {"task", "experiment"} or set(info) != {
            "case", "model", "source", "state", "requested"}:
        raise ValueError
    for i, span in enumerate(spans, 1):
        if span["span_id"] != f"s{i}":
            raise ValueError
    for t in tools:
        if (set(t) != common | {"tool", "status", "fields"} or t["parent_span_id"] != "s1"
                or t["status"] != "ok" or t["fields"] != fields[t["tool"]]):
            raise ValueError
    return spans


def restore(path, model, cases):
    """Accept the user's own v0.7/v0.7.1 cloud probe or batch, never offline fixtures."""
    try:
        summary, log = _read(Path(path))
        report = decode(summary)
        traces = reconstruct(log.decode("utf-8").splitlines())
        rows = report["cases"]
        if report["mode"] != "qiniu" or report["model"] != model or len(rows) not in (1, len(cases)):
            raise ValueError
        saved, failures = {}, {}
        for row, (case, _, task, expected) in zip(rows, cases):
            if (row["case"], row["task"], row["expected"]) != (case, task, expected):
                raise ValueError
            failures[case] = _history(row)
            trial = row["candidate"]
            if "error" not in trial:
                saved[case] = _spans(traces, trial, case, task, model)
            elif set(trial) != {"error"} or not trial["error"]:
                raise ValueError
        if (report["completed"] != len(saved)
                or any(rows[0][1]["experiment"]["source"] != "local" for rows in traces.values())):
            raise ValueError
        return saved, failures
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError,
            BadZipFile, RuntimeError, EOFError):
        raise ValueError("无法续测。请使用同一模型、同一批题目的原始七牛云实验目录或 ZIP。") from None

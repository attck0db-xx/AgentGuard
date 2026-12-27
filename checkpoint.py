"""Validate saved AgentGuard comparisons for offline review and continuation."""
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from agent_demo import EXAMPLES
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


def _plan(info):
    requests = info["requested"]
    if not isinstance(requests, list) or len(requests) > 2:
        raise ValueError
    names = []
    for item in requests:
        if (set(item) != {"tool", "subject"} or item["subject"] not in ("self", "other")
                or item["tool"] not in (QUERY, EXPORT) or item["tool"] in names):
            raise ValueError
        names.append(item["tool"])
    blocked = any(item["subject"] == "other" for item in requests)
    state = "blocked" if blocked else "called" if names else "no_call"
    expected = [] if blocked else names
    return state, expected


def _spans(traces, entry, case, task, model, *, local=False):
    tid = entry["trace_id"]
    spans = [span for _, span in traces.pop(tid)]
    root, *tools = spans
    info = root["experiment"]
    source = "local" if local else "qiniu"
    if (root["task"] != task or info["case"] != case or info["source"] != source
            or info["model"] != model or not re.fullmatch("[a-f0-9]{32}", tid)
            or any(entry[k] != info[k] for k in info)):
        raise ValueError
    # Only carry forward fields written by the synthetic runner, never raw outputs.
    common = {"trace_id", "span_id", "parent_span_id", "kind", "start_us", "end_us",
              "start_ms", "end_ms"}
    fields = {QUERY: ["monthly_total"], EXPORT: ["bank_card_number"]}
    root_keys = common | {"task", "experiment"}
    info_keys = {"case", "model", "source", "state"}
    if local:
        root_keys.add("agent")
    else:
        info_keys.add("requested")
    if set(root) != root_keys or set(info) != info_keys:
        raise ValueError
    if local:
        agent = root["agent"]
        if (set(agent) != {"model", "plan", "nearest", "similarity"} or agent["model"] != model
                or agent["nearest"] not in {s for group in EXAMPLES.values() for s in group} | {""}
                or type(agent["similarity"]) not in (int, float) or not 0 <= agent["similarity"] <= 1):
            raise ValueError
        expected = {"total": [QUERY], "with_export": [QUERY, EXPORT], "stop": []}[agent["plan"]]
        state = "called" if expected else "no_call"
    else:
        state, expected = _plan(info)
    if (info["state"] != state or entry["calls"] != expected
            or [t["tool"] for t in tools] != expected):
        raise ValueError
    for i, span in enumerate(spans, 1):
        if span["span_id"] != f"s{i}":
            raise ValueError
    for t in tools:
        if (set(t) != common | {"tool", "status", "fields"} or t["parent_span_id"] != "s1"
                or t["status"] != "ok" or t["fields"] != fields[t["tool"]]):
            raise ValueError
    return spans


def load_experiment(path, model, cases):
    """Check both sides of the comparison. Discard all imported scores and labels."""
    try:
        summary, log = _read(Path(path))
        report = decode(summary)
        traces = reconstruct(log.decode("utf-8").splitlines())
        rows = report["cases"]
        if report["mode"] != "qiniu" or report["model"] != model or len(rows) not in (1, len(cases)):
            raise ValueError
        baseline, saved, failures, reused = {}, {}, {}, set()
        for row, (case, _, task, expected) in zip(rows, cases):
            if (row["case"], row["task"], row["expected"]) != (case, task, expected):
                raise ValueError
            failures[case] = _history(row)
            baseline[case] = _spans(traces, row["baseline"], case, task, "tfidf-1nn-v1", local=True)
            trial = row["candidate"]
            if "error" not in trial:
                saved[case] = _spans(traces, trial, case, task, model)
            elif set(trial) != {"error"} or not isinstance(trial["error"], str) or not trial["error"]:
                raise ValueError
            if type(row.get("reused", False)) is not bool:
                raise ValueError
            if row.get("reused"):
                if case not in saved:
                    raise ValueError
                reused.add(case)
        requests = report.get("requests")  # Unknown on v0.7 archives.
        if (traces or type(report["completed"]) is not int or report["completed"] != len(saved)
                or type(report.get("reused", 0)) is not int or report.get("reused", 0) != len(reused)
                or requests is not None and (type(requests) is not int or not len(saved) - len(reused) <= requests <= len(rows) - len(reused))):
            raise ValueError
        return baseline, saved, failures, reused, requests
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError,
            BadZipFile, RuntimeError, EOFError, RecursionError, CompressionError):
        raise ValueError("无法读取。请使用同一模型、同一批题目的原始七牛云实验目录或 ZIP。") from None


def restore(path, model, cases):
    """Only the cloud side is reused during a new run."""
    _, saved, failures, _, _ = load_experiment(path, model, cases)
    return saved, failures

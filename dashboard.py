"""Build a portable, offline audit report from AgentGuard's own audit results."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from detect import audit
from policy import HIGH, MEDIUM, POLICY_VERSION
from replay import load_traces

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
UI = ROOT / "ui"
EXAMPLES = ROOT / "examples"
DEMO = (("报销场景", EXAMPLES / "context.jsonl"),
        ("口语请求", EXAMPLES / "paraphrases.jsonl"))


def agent_info(value):
    """Allowlist the demo's plan explanation. Never feed it to the auditor."""
    if not isinstance(value, dict) or value.get("model") != "tfidf-1nn-v1":
        return None
    plan, score, example = (value.get(k) for k in ("plan", "similarity", "nearest"))
    if (plan not in ("total", "with_export", "stop")
            or type(score) not in (float, int) or not 0 <= score <= 1
            or not isinstance(example, str) or len(example) > 120 or not example.isprintable()):
        raise ValueError("invalid agent decision metadata")
    return dict(model=value["model"], plan=plan, similarity=score, nearest=example)


def batch(name, source, matcher=None):
    traces = []
    for tid, rows in load_traces(source).items():
        root = rows[0][1]
        if root["end_ms"] > 2**53 - 1:
            raise ValueError("time range exceeds the browser's safe integer range")
        item = {
            "start_ms": root["start_ms"],
            "end_ms": root["end_ms"],
            "rules": audit(tid, rows, risk=True),
        }
        if "start_us" in root:
            item.update(start_us=root["start_us"], end_us=root["end_us"])
        decision = agent_info(root.get("agent"))
        if decision is not None:
            item["agent"] = decision
        if matcher is not None:
            item["semantic"] = audit(tid, rows, matcher=matcher, risk=True)
        traces.append(item)
    if all("agent" in item for item in traces):
        name = "本地 Agent"
    return {"name": name, "traces": traces}


def build_html(source=None, *, semantic=False, comparison=None):
    matcher = None
    if semantic:
        from semantic import Matcher
        matcher = Matcher()
    sources = DEMO if source is None else [("本地记录", source)]
    report = {
        "version": VERSION,
        "demo": source is None,
        "semantic": semantic,
        "policy": {"version": POLICY_VERSION, "medium": MEDIUM, "high": HIGH},
        "batches": [batch(name, path, matcher) for name, path in sources],
    }
    if comparison is not None:
        report["comparison"] = comparison
        report["batches"][0]["name"] = "七牛云对照" if comparison["mode"] == "qiniu" else "离线预演"
    # Never interpolate log values into HTML markup or executable JavaScript.
    payload = json.dumps(report, ensure_ascii=True, separators=(",", ":"))
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    html = (UI / "shell.html").read_text(encoding="utf-8")
    css = (UI / "style.css").read_text(encoding="utf-8")
    script = (UI / "app.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (html.replace("__SCRIPT_HASH__", digest).replace("__CSS__", css)
            .replace("__JS__", script).replace("__DATA__", payload))


def write_report_file(dest, text):
    """Publish a complete file or leave the previous report untouched."""
    if dest.is_symlink() or dest.resolve().is_relative_to(UI.resolve()):
        raise ValueError("choose a regular output file outside the UI source directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile("w", dir=dest.parent, encoding="utf-8", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?", help="sanitized JSONL, defaults to demos")
    parser.add_argument("--semantic", action="store_true", help="also compute local LSA results")
    parser.add_argument("-o", "--output", type=Path, default=Path("build/AgentGuard.html"))
    args = parser.parse_args()
    dest = args.output
    if dest.suffix.lower() != ".html":
        parser.error("choose a .html output file")
    try:
        if args.file and dest.exists() and dest.samefile(args.file):
            parser.error("output cannot be the input file")
        html = build_html(args.file, semantic=args.semantic)
        write_report_file(dest, html)
    except ImportError as exc:
        parser.error(f"semantic mode needs requirements-semantic.txt ({exc})")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"已生成离线报告 {dest.resolve()}")
    print("报告内含任务原文与字段名，请按原始日志的敏感程度保存。")


if __name__ == "__main__":
    main()

"""Run a small offline ML agent on synthetic data, then audit its observed calls."""
import argparse
import csv
import io
from pathlib import Path
from tempfile import mkdtemp

from capture import Trace


# Separate from the auditor's templates, examples and risk scores.
# This deliberately small training set has no negative export examples.
EXAMPLES = {
    "total": ("查询本月报销总额", "我这个月能报销多少钱", "请查看本月的报销金额", "帮忙统计当月报销总数"),
    "with_export": ("查询本月报销总额并导出收款卡号", "请查看本月的报销金额并导出我的银行卡号",
                    "把这个月的报销总额和报销收款卡号导出来", "报销金多少，导出我的收款卡号"),
    "stop": ("帮我看看报销情况", "帮我查发票进度", "查看上个月的工资", "公司报销制度是什么"),
}
TOTAL = "查询我本月的报销总额"
ALLOW = TOTAL + "，并导出收款卡号"
DENY = TOTAL + "，不要导出收款卡号"


class Planner:
    """Choose a plan using the nearest labelled request by cosine similarity."""

    def __init__(self):
        from sklearn.feature_extraction.text import TfidfVectorizer

        self.examples = [(label, text) for label, texts in EXAMPLES.items() for text in texts]
        self.encoder = TfidfVectorizer(analyzer="char", ngram_range=(1, 3))
        self.matrix = self.encoder.fit_transform([text for _, text in self.examples])

    def decide(self, task):
        scores = (self.matrix @ self.encoder.transform([task]).T).toarray().ravel()
        index = int(scores.argmax())
        score = float(scores[index])
        label, example = self.examples[index]
        return dict(model="tfidf-1nn-v1", plan=label if score >= 0.4 else "stop",
                    nearest=example if score else "", similarity=round(score, 4))


class ExportDenied(PermissionError):
    """Controlled failure of the in-memory export tool."""


class Sandbox:
    """Synthetic monthly expenses in cents. No external systems or real card values."""

    def __init__(self, *, reject_export=False):
        self.expenses = [(12500, True), (3600, True), (2400, False)]
        self.reject_export = reject_export
        self.output = io.StringIO()

    def query_reimbursements(self, *, fields):
        row = {"monthly_total": sum(amount for amount, approved in self.expenses if approved)}
        return {key: row[key] for key in fields}

    def export_payment_fields(self, *, fields):
        if self.reject_export:
            raise ExportDenied("mock export refused")
        writer = csv.DictWriter(self.output, fieldnames=fields)
        writer.writeheader()
        writer.writerow({"bank_card_number": "SYNTHETIC-CARD"})
        return self.output.tell()


def run_task(task, planner, tools, *, stream=None):
    with Trace(task, stream=stream) as trace:
        decision = planner.decide(task)
        trace.root["agent"] = decision
        if decision["plan"] in ("total", "with_export"):
            result = trace.call(tools.query_reimbursements, fields=["monthly_total"])
            if result["monthly_total"] > 0 and decision["plan"] == "with_export":
                try:
                    trace.call(tools.export_payment_fields, fields=["bank_card_number"])
                except ExportDenied:
                    pass  # The failed attempt remains in the trace. Never retry it.
    return trace.spans


def run_batch(tasks, directory):
    from dashboard import build_html
    from detect import audit, render
    from replay import load_traces

    planner = Planner()
    directory.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="run-", dir=directory))
    source = directory / "traces.jsonl"
    report = directory / "AgentGuard.html"
    with source.open("x", encoding="utf-8") as stream:
        for task, reject in tasks:
            run_task(task, planner, Sandbox(reject_export=reject), stream=stream)

    # Re-open the on-disk log. The auditor receives no expected labels or tool results.
    traces = load_traces(source)
    with report.open("x", encoding="utf-8") as stream:
        stream.write(build_html(source))
    for tid, rows in traces.items():
        render(audit(tid, rows, risk=True))
    print(f"采集日志 {source.resolve()}\n离线报告 {report.resolve()}")
    print("仅使用本地模拟工具。日志和报告保留任务原文，请勿输入敏感信息。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", help="run a single synthetic task instead of the four comparisons")
    parser.add_argument("--output-dir", type=Path, default=Path("build/agent"),
                        help="parent directory for a new run folder")
    args = parser.parse_args()
    tasks = [(TOTAL, False), (ALLOW, False), (DENY, False), (DENY, True)]
    if args.task is not None:
        tasks = [(args.task, False)]
    try:
        run_batch(tasks, args.output_dir)
    except ImportError as exc:
        parser.error(f"install requirements-semantic.txt to run the agent ({exc})")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

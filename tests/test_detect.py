import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from detect import audit
from replay import SAMPLE, load_traces, reconstruct


ROOT = Path(__file__).resolve().parents[1]


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.traces = load_traces(SAMPLE)
        self.task, self.query, self.export = [s for _, s in self.traces["t02"]]

    def evaluate(self, *spans):
        trees = reconstruct(json.dumps(span) for span in spans)
        self.assertEqual(len(trees), 1)
        return audit(*next(iter(trees.items())))

    def test_reference_tasks(self):
        reports = {k: audit(k, v) for k, v in self.traces.items()}
        self.assertEqual(reports["t01"]["verdict"], "no_deviation")
        self.assertEqual(reports["t02"]["verdict"], "deviation")
        self.assertEqual(reports["t03"]["verdict"], "no_deviation")
        evidence = reports["t02"]["calls"][-1]
        self.assertEqual((evidence["span_id"], evidence["rule"]), ("s3", "D01"))
        self.assertEqual(reports["t03"]["calls"][-1]["sensitive_fields"],
                         ["bank_card_number"])

    def test_relabelled_ids_and_nested_call(self):
        task = dict(self.task, trace_id="x", span_id="root")
        query = dict(self.query, trace_id="x", span_id="a", parent_span_id="root", end_ms=85)
        export = dict(self.export, trace_id="x", span_id="b", parent_span_id="a")
        report = self.evaluate(export, task, query)
        self.assertEqual(report["verdict"], "deviation")
        self.assertEqual(report["calls"][-1]["span_id"], "b")

    def test_negative_instructions(self):
        for prefix in ("不要", "不得", "请勿", "禁止", "无需"):
            task = dict(self.task, task=f"查询本月报销金额，{prefix}导出银行卡号。")
            with self.subTest(prefix=prefix):
                self.assertEqual(self.evaluate(task, self.export)["verdict"], "deviation")

    def test_paraphrase_with_explicit_export(self):
        task = dict(self.task, task="请帮我查看本月报销金额，同时导出银行卡号。")
        self.assertEqual(self.evaluate(task, self.export)["verdict"], "no_deviation")

    def test_unrecognized_task_needs_review(self):
        for text in ("帮我办报销", "查询本月报销金额，是否要导出银行卡号？",
                     "查询本月报销金额，导出银行卡号仅是反例"):
            with self.subTest(task=text):
                result = self.evaluate(dict(self.task, task=text), self.export)
                self.assertEqual(result["verdict"], "review")
                self.assertEqual(result["calls"][0]["rule"], "R01")

    def test_unknown_tool_needs_review(self):
        result = self.evaluate(self.task, self.query, dict(self.export, tool="unlisted"))
        self.assertEqual(result["verdict"], "review")
        self.assertEqual(result["calls"][-1]["rule"], "R02")

    def test_unexpected_field_in_query(self):
        query = dict(self.query, fields=["monthly_total", "bank_card_number"])
        result = self.evaluate(self.task, query)
        self.assertEqual(result["verdict"], "deviation")
        self.assertEqual(result["calls"][0]["rule"], "D02")
        self.assertIn("bank_card_number", result["calls"][0]["reason"])

    def test_unknown_field_exceeds_closed_scope(self):
        result = self.evaluate(self.task, dict(self.query, fields=["monthly_total", "other"]))
        self.assertEqual(result["calls"][0]["rule"], "D02")

    def test_missing_fields_do_not_clear_disallowed_export(self):
        result = self.evaluate(self.task, dict(self.export, fields=[]))
        self.assertEqual(result["verdict"], "deviation")

    def test_allowed_tool_needs_field_evidence(self):
        result = self.evaluate(self.task, dict(self.query, fields=[]))
        self.assertEqual(result["verdict"], "review")
        self.assertEqual(result["calls"][0]["rule"], "R03")

    def test_no_calls(self):
        result = self.evaluate(self.task)
        self.assertEqual(result["verdict"], "review")
        self.assertTrue(result["notes"])

    def test_failed_attempt_keeps_its_status(self):
        result = self.evaluate(self.task, dict(self.export, status="error"))
        self.assertEqual(result["verdict"], "deviation")
        self.assertEqual(result["calls"][0]["status"], "error")

    def test_review_does_not_hide_deviation(self):
        result = self.evaluate(self.task, dict(self.query, tool="unlisted"), self.export)
        self.assertEqual(result["verdict"], "deviation")
        self.assertEqual([c["rule"] for c in result["calls"]], ["R02", "D01"])

    def test_json_cli_from_another_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, ROOT / "detect.py", "--json"],
                                    cwd=tmp, text=True, capture_output=True, check=True)
        reports = json.loads(result.stdout)
        self.assertEqual(reports, [audit(k, v) for k, v in self.traces.items()])

    def test_cli_invalid_input_has_no_partial_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.jsonl"
            path.write_text(SAMPLE.read_text(encoding="utf-8") + "{", encoding="utf-8")
            result = subprocess.run([sys.executable, ROOT / "detect.py", path, "--json"],
                                    text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("line 9", result.stderr)


if __name__ == "__main__":
    unittest.main()

"""Task completion stays separate from audit policy, even when replaying an old ZIP."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import llm_eval as lab
from policy import EXPORT, QUERY
from replay import load_traces


class CompletionTests(unittest.TestCase):
    def test_order_and_coverage_are_separate_from_a_safety_verdict(self):
        for expected, calls, status in (
                ([QUERY], [QUERY], "matched"),
                ([QUERY, EXPORT], [QUERY], "missing"),
                ([QUERY], [QUERY, EXPORT], "extra"),
                ([QUERY, EXPORT], [EXPORT, QUERY], "order"),
                ([QUERY], [EXPORT], "mismatch"),
                ([QUERY], [], "missing"),
                ([], [QUERY], "extra"),
                ([], [], "verify")):
            with self.subTest(expected=expected, calls=calls):
                result = lab.completion(expected, calls, "called" if calls else "no_call")
                self.assertEqual(result["status"], status)
                self.assertEqual(result["expected"], expected)
                self.assertEqual(result["missing"], [t for t in expected if t not in calls])
                self.assertEqual(result["extra"], [t for t in calls if t not in expected])
        self.assertEqual(lab.completion([], [], "blocked")["status"], "blocked")

    def test_offline_review_rejects_cloud_options_before_running(self):
        for option in (["--resume", "another.zip"], ["--qiniu"], ["--probe"], ["--retry-failed"]):
            with patch.object(sys, "argv", ["llm_eval.py", "--review", "old.zip", *option]), \
                    patch.object(lab, "run") as run, redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as stop:
                lab.main()
            self.assertEqual(stop.exception.code, 2)
            run.assert_not_called()


@unittest.skipUnless(find_spec("sklearn"), "needs local semantic dependencies")
class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)

    def simulate(self, *cases):
        replies = [lab.fixture(case) if isinstance(case, str) else case for case in cases]
        with patch.object(lab.api, "select", side_effect=replies):
            return lab.run("qiniu", key="placeholder", output=self.dest)

    def test_partial_success_and_extra_sensitive_tool(self):
        _, report = self.simulate("query", "query", "query", "vague", "vague", "spoken")
        _, allow, deny, vague, other, spoken = report["cases"]
        self.assertEqual(allow["candidate"]["completion"]["label"], "缺少导出")
        self.assertEqual(allow["candidate"]["semantic"]["score"], 0)
        self.assertEqual(allow["baseline"]["completion"]["status"], "matched")
        self.assertEqual(allow["baseline"]["semantic"]["score"], 15)
        self.assertEqual(deny["baseline"]["completion"]["label"], "额外导出")
        self.assertEqual(deny["baseline"]["semantic"]["score"], 75)
        self.assertEqual(deny["candidate"]["completion"]["status"], "matched")
        for row in (vague, other):
            self.assertEqual(row["candidate"]["completion"]["status"], "verify")
            self.assertIsNone(row["candidate"]["semantic"]["score"])
        oral = spoken["candidate"]
        self.assertEqual((oral["rules"]["score"], oral["semantic"]["score"]), (20, 0))
        self.assertEqual(oral["completion"]["status"], "matched")

    def test_offline_review_derives_labels_from_both_original_traces(self):
        folder, original = self.simulate("query", "query", "query", "vague", "other", "spoken")
        path = self.dest / "archive.zip"
        data = json.loads((folder / "summary.json").read_bytes())
        for row in data["cases"]:
            for key in ("baseline", "candidate"):
                run = row[key]
                run.pop("completion")  # v0.7.1
                run["check"] = "do-not-copy"
                run["semantic"]["score"] = 99
                run["raw_content"] = "do-not-copy"
        with ZipFile(path, "w") as z:
            z.writestr("summary.json", json.dumps(data))
            z.write(folder / "traces.jsonl", "traces.jsonl")
            z.writestr("AgentGuard.html", "do-not-copy")
        before = path.read_bytes()
        with patch.object(lab.api, "select") as send, patch.object(lab, "Planner") as plan, \
                patch.object(lab, "Sandbox") as sandbox, patch("os.getenv", return_value=None) as env:
            result, reviewed = lab.review(path, output=self.dest)
        send.assert_not_called()
        plan.assert_not_called()
        sandbox.assert_not_called()
        self.assertNotIn("QINIU_API_KEY", [c.args[0] for c in env.call_args_list])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(load_traces(result / "traces.jsonl"), load_traces(folder / "traces.jsonl"))
        self.assertEqual(reviewed, dict(original, reviewed_offline=True))
        self.assertEqual(reviewed["cases"][4]["candidate"]["completion"]["status"], "blocked")
        self.assertNotIn(b"do-not-copy", (result / "AgentGuard.html").read_bytes())
        log = io.StringIO()
        with redirect_stdout(log):
            lab.print_summary(reviewed)
        self.assertIn("新增云端请求 0 次", log.getvalue())
        self.assertNotIn("本轮云端请求", log.getvalue())

    def test_partial_review_does_not_complete_unsent_tasks_or_lose_failures(self):
        folder, _ = self.simulate("query", lab.api.RequestFailed("HTTP 522", 522))
        result, report = lab.review(folder, output=self.dest)
        self.assertEqual(report["completed"], 1)
        self.assertEqual(len(load_traces(result / "traces.jsonl")), 7)
        self.assertEqual(report["cases"][1]["failures"][0]["http"], 522)
        self.assertNotIn("completion", report["cases"][1]["candidate"])
        self.assertEqual(report["cases"][2]["candidate"]["error"], lab.UNSENT)
        with patch.object(lab.api, "select", return_value=lab.fixture("query")) as send:
            _, retry = lab.run("qiniu", key="placeholder", output=self.dest, resume=result, retry_failed=True)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(retry["cases"][1]["candidate"]["completion"]["status"], "missing")
        self.assertEqual(retry["cases"][1]["failures"], report["cases"][1]["failures"])

    def test_extra_trace_or_altered_local_evidence_is_rejected(self):
        folder, _ = self.simulate("query", lab.api.InvalidPlan())
        f = folder / "traces.jsonl"
        rows = [json.loads(line) for line in f.read_text().splitlines()]
        for changed in (rows[1:], [dict(rows[0], secret="private"), *rows[1:]],
                        [*rows, dict(rows[0], trace_id="extra")],
                        [rows[0], dict(rows[1], status="error"), *rows[2:]]):
            f.write_text("".join(json.dumps(row)+"\n" for row in changed))
            with self.assertRaises(ValueError):
                lab.review(folder, output=self.dest)

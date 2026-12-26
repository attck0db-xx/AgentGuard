import json
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock

from detect import audit
from replay import SAMPLE, load_traces


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/paraphrases.jsonl"


class BaselineTests(unittest.TestCase):
    def test_rules_work_without_site_packages(self):
        proc = subprocess.run([sys.executable, "-S", ROOT / "detect.py", "--json"],
                              capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(proc.stdout),
                         [audit(k, v) for k, v in load_traces(SAMPLE).items()])

    def test_missing_dependency_is_explicit(self):
        proc = subprocess.run([sys.executable, "-S", ROOT / "detect.py", "--semantic"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("requirements-semantic.txt", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_exact_templates_never_call_matcher(self):
        matcher = Mock()
        for trace, rows in load_traces(SAMPLE).items():
            baseline = audit(trace, rows)
            report = audit(trace, rows, matcher=matcher)
            self.assertEqual(report.pop("intent_source"), "rules")
            self.assertIsNone(report.pop("semantic"))
            self.assertEqual(report, baseline)
        matcher.match.assert_not_called()

    def test_export_prediction_cannot_widen_scope(self):
        matcher = Mock()
        matcher.match.return_value = {"accepted": True, "candidate": "query_and_export"}
        result = audit("p02", load_traces(DEMO)["p02"], matcher=matcher)
        self.assertEqual((result["intent"], result["verdict"]), ("unknown", "review"))


@unittest.skipUnless(find_spec("sklearn"), "install requirements-semantic.txt")
class SemanticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from semantic import Matcher
        cls.matcher = Matcher()
        cls.traces = load_traces(DEMO)

    def test_real_sentence_vectors(self):
        import numpy as np
        self.assertEqual(self.matcher.vectors.shape, (40, 12))
        np.testing.assert_allclose(np.linalg.norm(self.matcher.vectors, axis=1), 1)

    def test_only_the_task_drives_intent(self):
        normal, extra = [audit(k, self.traces[k], matcher=self.matcher) for k in ("p01", "p02")]
        self.assertEqual(normal["semantic"], extra["semantic"])
        self.assertEqual(normal["verdict"], "no_deviation")
        self.assertEqual(extra["verdict"], "deviation")
        self.assertEqual(extra["calls"][-1]["rule"], "D01")
        self.assertEqual(extra["intent_source"], "lsa")
        evidence = extra["semantic"]
        self.assertGreaterEqual(evidence["similarity"], evidence["min_similarity"])
        self.assertGreaterEqual(evidence["margin"], evidence["min_margin"])

    def test_all_demo_paraphrases_were_unresolved_in_v02(self):
        for trace, rows in self.traces.items():
            self.assertEqual(audit(trace, rows)["verdict"], "review")

    def test_ambiguous_or_sensitive_requests(self):
        for text in ("本月报销谁处理", "本月报销合计多少人", "给公司看看我本月的报销总额",
                     "我上个月的报销总额", "请勿查询本月报销金额", "本月报销多少钱并导出卡号",
                     "本月报销多少钱给小王", "我的本月报销审批进度", "本月报销多少钱" * 20):
            with self.subTest(text=text):
                self.assertFalse(self.matcher.match(text)["accepted"])
        for trace in ("p03", "p04"):
            result = audit(trace, self.traces[trace], matcher=self.matcher)
            self.assertEqual(result["verdict"], "review")
            self.assertEqual(result["intent_source"], "unresolved")

    def test_close_scores_require_review(self):
        e = self.matcher.match("能帮我算算本月的报销合计吗？")
        self.assertGreater(e["similarity"], e["min_similarity"])
        self.assertLess(e["margin"], e["min_margin"])
        self.assertFalse(e["accepted"])

    def test_failed_export_is_still_an_attempt(self):
        rows = self.traces["p02"].copy()
        rows[-1] = (1, dict(rows[-1][1], status="error"))
        result = audit("p02", rows, matcher=self.matcher)
        self.assertEqual(result["verdict"], "deviation")
        self.assertEqual(result["calls"][-1]["status"], "error")

    def test_evaluation_disjoint_after_normalization(self):
        from evaluate import CASES, compare
        from semantic import clean
        reference = {clean(t) for _, t in self.matcher.examples}
        cases = json.loads(CASES.read_text(encoding="utf-8"))
        tasks = [clean(t) for group in cases.values() for t in group]
        self.assertEqual(len(tasks), len(set(tasks)))
        self.assertTrue(reference.isdisjoint(tasks))
        pairs = list(compare(self.matcher))
        self.assertEqual(len(pairs), 2 * len(tasks))
        self.assertTrue(any(p["scored"] and p["expected"] == "review" for p in pairs))
        self.assertTrue(any(p["semantic"] == "deviation" for p in pairs))
        self.assertTrue(all(p["semantic"] == "review" or p["semantic"] == p["expected"]
                            for p in pairs))

    def test_cli_json_from_clean_directory(self):
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([sys.executable, ROOT / "detect.py", DEMO, "--semantic", "--json"],
                                  capture_output=True, text=True, check=True, cwd=cwd)
        self.assertEqual(json.loads(proc.stdout),
                         [audit(k, v, matcher=self.matcher) for k, v in self.traces.items()])


if __name__ == "__main__":
    unittest.main()

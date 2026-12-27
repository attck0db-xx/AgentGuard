import base64
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from dashboard import DEMO, ROOT, build_html
from detect import audit
from replay import load_traces


def data(html):
    match = re.search(r'<script type="application/json" id="audit-data">(.*?)</script>', html, re.S)
    return json.loads(match[1])


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.source = self.dir / "private.jsonl"

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-S", ROOT / "dashboard.py", *args],
                              cwd=self.dir, capture_output=True, text=True)

    def sample(self, **kwargs):
        root = dict(trace_id="sample", span_id="root", kind="task", parent_span_id=None,
                    task="查询我本月的报销总额", start_ms=12, end_ms=34)
        self.source.write_text(json.dumps({**root, **kwargs}), encoding="utf-8")

    def test_version_and_scoring_policy_are_separate(self):
        report = data(build_html())
        self.assertEqual(report["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())
        self.assertRegex(report["version"], r"^\d+\.\d+\.\d+$")
        from policy import POLICY_VERSION
        self.assertEqual(report["policy"]["version"], POLICY_VERSION)

    def test_default_reports_match_detector_including_unscored(self):
        report = data(build_html())
        self.assertTrue(report["demo"])
        self.assertFalse(report["semantic"])
        self.assertEqual([len(b["traces"]) for b in report["batches"]], [9, 4])
        for batch, (name, source) in zip(report["batches"], DEMO):
            self.assertEqual(batch["name"], name)
            expected = [audit(k, rows, risk=True) for k, rows in load_traces(source).items()]
            self.assertEqual([t["rules"] for t in batch["traces"]], expected)
            self.assertTrue(all("semantic" not in t for t in batch["traces"]))

    @unittest.skipUnless(find_spec("sklearn"), "requires semantic dependencies")
    def test_semantic_mode_keeps_both_verdicts(self):
        report = data(build_html(semantic=True))
        traces = {t["rules"]["trace_id"]: t for t in report["batches"][1]["traces"]}
        pair = traces["p02"]
        self.assertEqual(pair["rules"]["verdict"], "review")
        self.assertEqual(pair["semantic"]["verdict"], "deviation")
        self.assertEqual(pair["semantic"]["intent_source"], "lsa")
        self.assertEqual(pair["semantic"]["risk"]["score"], 75)

    def test_local_data_is_text_and_unneeded_fields_are_excluded(self):
        task = '查看 </script><b>模拟</b> & "测试" __JS__'
        self.sample(task=task, ignored="unused_value")
        html = build_html(self.source)
        self.assertNotIn("<b>模拟</b>", html)
        self.assertNotIn("unused_value", html)
        self.assertNotIn(self.source.name, html)
        self.assertEqual(html.count("</script>"), 2)
        report = data(html)
        self.assertFalse(report["demo"])
        self.assertEqual(len(report["batches"]), 1)
        item, = report["batches"][0]["traces"]
        self.assertEqual(item["rules"]["task"], task)
        self.assertIsNone(item["rules"]["risk"]["score"])
        self.assertEqual((item["start_ms"], item["end_ms"]), (12, 34))

    def test_standalone_script_matches_policy(self):
        html = build_html()
        script, = re.findall(r"<script>(.*?)</script>", html, re.S)
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn(f"default-src 'none'; script-src 'sha256-{digest}'", html)
        self.assertNotIn("<script src=", html)
        self.assertNotIn("<link ", html)

    def test_default_cli_outside_project_uses_only_stdlib(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((self.dir / "build/AgentGuard.html").read_text(encoding="utf-8"),
                         build_html())

    def test_missing_dependency_does_not_silently_change_mode(self):
        proc = self.run_cli("--semantic")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("requirements-semantic.txt", proc.stderr)
        self.assertFalse((self.dir / "build/AgentGuard.html").exists())

    def test_bad_input_does_not_replace_a_valid_report(self):
        dest = self.dir / "report.html"
        dest.write_text("keep", encoding="utf-8")
        self.source.write_text("{}", encoding="utf-8")
        proc = self.run_cli(self.source, "-o", dest)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("line 1", proc.stderr)
        self.assertEqual(dest.read_text(encoding="utf-8"), "keep")

    def test_reject_unsafe_time_range(self):
        self.sample(end_ms=2**53)
        with self.assertRaisesRegex(ValueError, "safe integer"):
            build_html(self.source)

    def test_no_writes_to_input_or_template(self):
        self.sample()
        path = self.source.rename(self.dir / "same.html")
        before = path.read_bytes()
        for dest in (path, self.source, ROOT / "ui/unused-test-path.html"):
            self.assertEqual(self.run_cli(path, "-o", dest).returncode, 2)
            self.assertEqual(path.read_bytes(), before)

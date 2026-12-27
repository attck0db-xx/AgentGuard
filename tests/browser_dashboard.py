"""Optional offline acceptance tests. Run separately with Playwright and Chromium."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def generate(dest, *args):
    subprocess.run([sys.executable, ROOT / "dashboard.py", *args, "-o", dest],
                   check=True, stdout=subprocess.DEVNULL)
    return dest.as_uri()


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.tmp = Path(directory.name)
        cls.url = generate(cls.tmp / "demo.html", "--semantic")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("AGENTGUARD_CHROMIUM"),
                                         args=["--disable-gpu"])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = p = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(4000)
        self.errors = []
        p.on("pageerror", lambda exc: self.errors.append(str(exc)))
        p.on("request", lambda req: self.errors.append(req.url)
             if req.url.startswith(("http:", "https:")) else None)
        p.goto(self.url)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def export(self):
        with self.page.expect_download() as download:
            self.page.locator(".heading .primary").click()
        return json.loads(download.value.path().read_text(encoding="utf-8"))

    def test_overview_filters_search_sort_and_export(self):
        p = self.page
        version = (ROOT / "VERSION").read_text().strip()
        self.assertEqual(p.locator("#version").inner_text(), "v" + version)
        self.assertEqual(self.export()["version"], version)
        self.assertEqual(p.locator(".legend-row b").all_text_contents(), ["4", "2", "2", "1"])
        self.assertEqual(p.locator(".stat strong").all_text_contents(), ["5", "2", "2"])
        p.locator("#help").click()
        p.get_by_label("关闭").click()
        p.locator(".sort-btn").click()
        self.assertEqual(p.locator(".task-id").first.inner_text(), "normal")
        p.locator(".legend-row").first.click()
        self.assertEqual(p.locator(".task-row").count(), 4)
        p.get_by_label("搜索任务").fill("SEquenCE")
        self.assertEqual([r["trace_id"] for r in self.export()["records"]], ["sequence"])
        p.get_by_label("筛选判定").select_option("review")
        self.assertTrue(p.locator("#export").is_disabled())
        p.get_by_text("清除筛选").click()
        p.locator(".stat.review").click()
        self.assertEqual(p.locator(".task-row").count(), 2)
        p.get_by_label("筛选风险").select_option("unscored")
        p.locator(".investigate").click()
        self.assertIn("暂不评分", p.locator(".factors").inner_text())
        self.assertIsNone(self.export()["records"][0]["risk"]["score"])

    def test_linked_node_and_score_breakdown(self):
        p = self.page
        p.get_by_text("sequence", exact=True).click()
        active = p.locator(".wf-row[aria-pressed=true] .mono")
        self.assertEqual(active.inner_text(), "s3")
        p.get_by_text("查看研判").click()
        self.assertEqual(p.locator(".factor b").all_text_contents(), ["+45", "+15", "+15", "+15"])
        self.assertIn("相隔 10 ms", p.locator(".related").inner_text())
        p.locator(".related").click()
        self.assertEqual(active.inner_text(), "s2")
        self.assertIn("bank_card_number", p.locator(".details").inner_text())
        p.locator(".details button").click()
        self.assertEqual(active.inner_text(), "s1")
        p.get_by_label("选择任务").select_option(label="nested")
        self.assertEqual(active.inner_text(), "s3")
        self.assertEqual(p.locator(".details button").inner_text(), "s2")
        p.get_by_text("查看研判").click()
        self.assertIn("C01", p.locator(".factors").inner_text())
        p.get_by_label("选择任务").select_option(label="overlap")
        self.assertEqual(p.locator(".number strong").inner_text(), "75")
        self.assertEqual(p.locator(".related").count(), 0)
        p.get_by_label("选择节点").select_option("0")
        self.assertIn("s2", p.locator(".facts-label").inner_text())

    def test_manual_review_is_per_mode_and_temporary(self):
        p = self.page
        p.get_by_label("场景数据").select_option("1")
        row = p.locator(".task-row").filter(has_text="p02")
        self.assertIn("75", row.inner_text())
        row.locator(".investigate").click()
        self.assertIn("相似度", p.locator(".semantic").inner_text())
        p.get_by_label("人工结论").select_option("verify")
        p.get_by_label("研判备注").fill("核对工具记录")
        record, = self.export()["records"]
        self.assertEqual(record["trace_id"], "p02")
        self.assertEqual(record["manual_review"]["note"], "核对工具记录")
        self.assertEqual(record["manual_review"]["result"], "verify")
        p.get_by_text("返回概览").click()
        p.get_by_label("检测模式").select_option("rules")
        self.assertIn("50", row.inner_text())
        self.assertIn("需复核", row.inner_text())
        self.assertTrue(all(r["manual_review"] is None for r in self.export()["records"]))
        p.get_by_label("检测模式").select_option("semantic")
        row.locator(".investigate").click()
        self.assertEqual(p.get_by_label("研判备注").input_value(), "核对工具记录")
        p.reload()
        p.get_by_label("场景数据").select_option("1")
        self.assertTrue(all(r["manual_review"] is None for r in self.export()["records"]))

    def test_viewports(self):
        p = self.page
        for width in (320, 390, 768, 1024, 1440):
            p.set_viewport_size({"width": width, "height": 850})
            for i in range(3):
                p.locator("nav button").nth(i).click()
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                self.assertTrue(p.locator("h1").is_visible())

    def test_paired_comparison_to_review_and_export(self):
        dest = self.tmp / "comparison"
        subprocess.run([sys.executable, ROOT / "llm_eval.py", "--output-dir", dest],
                       check=True, stdout=subprocess.DEVNULL)
        report, = dest.glob("offline-*/AgentGuard.html")
        p = self.page
        p.goto(report.as_uri())
        self.assertIn("固定响应", p.locator(".comparison h2").inner_text())
        self.assertEqual(p.locator(".pair-link").count(), 12)
        find_pair = lambda title: p.locator(".pair-row").filter(has_text=title)
        self.assertIn("75 分", find_pair("禁止导出").locator(".pair-link").first.inner_text())
        self.assertIn("0 分", find_pair("禁止导出").locator(".pair-link").last.inner_text())
        find_pair("权限边界").locator(".pair-link").last.click()
        self.assertIn("拒绝整组提议", p.locator(".decision").inner_text())
        self.assertEqual(p.locator("button.wf-row").count(), 1)
        record, = self.export()["records"]
        self.assertEqual(record["experiment"]["state"], "blocked")
        self.assertEqual(record["calls"], [])
        self.assertIsNone(record["risk"]["score"])
        p.get_by_text("返回概览").click()
        p.get_by_label("检测模式").select_option("rules")
        self.assertIn("需复核", find_pair("口语请求").inner_text())
        for width in (320, 390, 768, 1280):
            p.set_viewport_size({"width": width, "height": 800})
            self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)

    def test_reused_probe_and_failure_evidence(self):
        dest = self.tmp / "continuation"
        script = """
import sys
from unittest.mock import patch
import llm_eval as lab
import qiniu_client as api
with patch.object(api, "select", side_effect=[lab.fixture("query"),api.RequestFailed("HTTP 522",522,"ref-22")]):
    path, _ = lab.run("qiniu", key="test-placeholder", output=sys.argv[1])
with patch.object(api, "select", return_value=lab.fixture("export")):
    resumed, _ = lab.run("qiniu", key="test-placeholder", resume=path, retry_failed=True, output=sys.argv[1])
print((resumed / "AgentGuard.html").as_uri())
"""
        url = subprocess.check_output([sys.executable, "-c", script, dest], cwd=ROOT, text=True)
        p = self.page
        p.goto(url.strip())
        self.assertIn("沿用 1 条 · 本轮请求 1 次", p.locator(".comparison").inner_text())
        p.locator(".attempts summary").click()
        self.assertIn("HTTP 522", p.locator(".attempts").inner_text())
        self.assertIn("接口返回非成功状态", p.locator(".attempts").inner_text())
        self.assertIn("ref-22", p.locator(".attempts").inner_text())
        self.assertEqual(p.locator(".pair-error").count(), 4)
        self.assertIn("已恢复", p.locator(".attempts").inner_text())
        p.locator(".pair-filter").filter(has_text="缺少结果").click()
        self.assertEqual(len(self.export()["records"]), 4)
        self.assertEqual(p.locator(".attempts").count(), 0)

    def test_task_and_risk_filters_preserve_both_sides_in_review(self):
        script = """
import sys
from unittest.mock import patch
import llm_eval as lab
replies = [lab.fixture(c) for c in ("query", "query", "query", "vague", "vague", "spoken")]
with patch.object(lab.api, "select", side_effect=replies):
    path, _ = lab.run("qiniu", key="placeholder", output=sys.argv[1])
result, _ = lab.review(path, output=sys.argv[1])
print((result / "AgentGuard.html").as_uri())
"""
        url = subprocess.check_output([sys.executable, "-c", script, self.tmp], cwd=ROOT, text=True)
        p = self.page
        p.goto(url.strip())
        self.assertIn("新增请求 0 次", p.locator(".comparison").inner_text())
        filters = p.locator(".pair-filter")
        filters.filter(has_text="动作偏差").click()
        self.assertEqual(p.locator(".pair-link").count(), 4)
        self.assertEqual(len(self.export()["records"]), 4)
        self.assertEqual(p.locator(".ring-center strong").inner_text(), "4")
        missing = p.locator(".pair-link").filter(has_text="缺少导出")
        self.assertIn("0 分", missing.inner_text())
        missing.click()
        self.assertIn("实际 查询", p.locator(".decision").inner_text())
        p.get_by_text("查看研判").click()
        self.assertIn("缺少导出", p.locator(".facts").inner_text())
        record, = self.export()["records"]
        self.assertEqual(record["experiment"]["completion"]["missing"], ["export_payment_fields"])
        self.assertEqual(record["risk"]["score"], 0)
        p.get_by_text("返回概览").click()
        filters.filter(has_text="高风险").click()
        self.assertEqual(p.locator(".pair-link").count(), 2)
        self.assertEqual({r["risk"]["score"] for r in self.export()["records"]}, {75, 0})
        p.get_by_label("检测模式").select_option("rules")
        self.assertIn("额外导出", p.locator(".comparison").inner_text())
        filters.filter(has_text="待核实").click()
        self.assertEqual(p.locator(".pair-link").count(), 4)
        self.assertTrue(all(r["risk"]["score"] is None for r in self.export()["records"]))

    def test_live_agent_capture_to_evidence(self):
        dest = self.tmp / "capture"
        subprocess.run([sys.executable, ROOT / "agent_demo.py", "--output-dir", dest],
                       check=True, stdout=subprocess.DEVNULL)
        source, = dest.glob("run-*/traces.jsonl")
        spans = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(spans), 11)
        p = self.page
        p.goto(source.with_name("AgentGuard.html").as_uri())
        self.assertIn("本地 Agent", p.locator(".run-info").inner_text())
        self.assertEqual(p.locator(".task-row .score b").all_text_contents(), ["75", "60", "15", "0"])
        p.locator(".task-id").first.click()
        self.assertIn("不要导出", p.locator(".task-original").inner_text())
        self.assertIn("查询并导出", p.locator(".decision").inner_text())
        self.assertIn("µs", p.locator(".details").inner_text())
        p.get_by_text("查看研判").click()
        record, = self.export()["records"]
        root, query, export = [s for s in spans if s["trace_id"] == record["trace_id"]]
        self.assertEqual(record["task_time"]["end_us"], root["end_us"])
        self.assertEqual(record["agent"], root["agent"])
        self.assertEqual([c["start_us"] for c in record["calls"]],
                         [query["start_us"], export["start_us"]])
        self.assertEqual(record["risk"]["score"], 75)
        self.assertNotIn("SYNTHETIC-CARD", json.dumps(record))
        p.set_viewport_size({"width": 320, "height": 750})
        for i in range(3):
            p.locator("nav button").nth(i).click()
            self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 320)

    def test_custom_report_pagination_and_literal_text(self):
        task = '</script><b id="sample">示例</b>'
        source = self.tmp / "traces.jsonl"
        with source.open("w", encoding="utf-8") as out:
            for i in range(12):
                common = dict(trace_id=f"test-{i:02d}", start_ms=10, end_ms=10)
                print(json.dumps(dict(common, kind="task", task=task, span_id="a",
                                      parent_span_id=None)), file=out)
                print(json.dumps(dict(common, kind="tool", tool="constructor", fields=["field"],
                                      status="ok", span_id="b", parent_span_id="a")), file=out)
        p = self.page
        p.goto(generate(self.tmp / "custom.html", source))
        self.assertEqual(p.locator("#sample").count(), 0)
        self.assertEqual(p.locator(".task-row").count(), 10)
        p.get_by_label("下一页").click()
        self.assertEqual(p.locator(".task-row").count(), 2)
        self.assertEqual(len(self.export()["records"]), 12)
        p.get_by_label("搜索任务").fill("field")
        p.locator(".task-id").first.click()
        self.assertEqual(p.locator("h3").inner_text(), task)
        self.assertIn("constructor", p.locator(".details").inner_text())


if __name__ == "__main__":
    unittest.main()

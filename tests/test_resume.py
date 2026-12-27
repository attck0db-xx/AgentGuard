import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import llm_eval as lab
import qiniu_client as api
from checkpoint import restore
from replay import load_traces

TOKEN = "dummy-test-placeholder"


def respond(task, *_):
    return lab.fixture(next(c[0] for c in lab.CASES if c[2] == task))


class FailureTests(unittest.TestCase):
    @patch("http.client.HTTPSConnection")
    def test_522_only_copies_safe_reference(self, connect):
        res = connect.return_value.getresponse.return_value
        res.status = 522
        for ref in ("req-1234", TOKEN, "sk-other", "response\nbody"):
            res.getheader.return_value = ref
            with self.assertRaises(api.RequestFailed) as caught:
                api.select(lab.TOTAL, api.DEFAULT_MODEL, TOKEN)
            self.assertEqual(caught.exception.status, 522)
            self.assertEqual(caught.exception.request_id, ref if ref == "req-1234" else None)
        res.read.assert_not_called()

    def test_bad_archive_cannot_trigger_requests(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(api, "select") as send:
            f = Path(tmp) / "bad.zip"
            f.write_bytes(b"not a ZIP")
            with self.assertRaises(ValueError):
                lab.run("qiniu", resume=f, key=TOKEN)
            with ZipFile(f, "w") as z:
                z.writestr("summary.json", b"x" * (1024 * 1024 + 1))
                z.writestr("traces.jsonl", "")
            with self.assertRaises(ValueError):
                lab.run("qiniu", resume=f, key=TOKEN)
            send.assert_not_called()


@unittest.skipUnless(find_spec("sklearn"), "requires local planner dependencies")
class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)

    def run_mock(self, replies=respond, **opts):
        with patch.object(api, "select", side_effect=replies) as send:
            folder, report = lab.run("qiniu", key=TOKEN, output=self.dest, **opts)
        return folder, report, [call.args[0] for call in send.call_args_list]

    def old_archive(self, folder):
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        del summary["reused"], summary["requests"]
        for row in summary["cases"]:
            del row["reused"], row["failures"]
        path = self.dest / "old.zip"
        with ZipFile(path, "w") as z:
            z.writestr("summary.json", json.dumps(summary, ensure_ascii=False))
            z.write(folder / "traces.jsonl", "traces.jsonl")
            z.writestr("AgentGuard.html", "ignored")
        return path

    def test_legacy_probe_becomes_six_cases_without_repeating_query(self):
        probe, old, _ = self.run_mock(probe=True)
        zip_path = self.old_archive(probe)
        folder, report, calls = self.run_mock(resume=zip_path)
        self.assertEqual(calls, [c[2] for c in lab.CASES[1:]])
        self.assertEqual((report["completed"], report["reused"], report["requests"]), (6, 1, 5))
        first = old["cases"][0]["candidate"]["trace_id"]
        self.assertEqual(load_traces(folder / "traces.jsonl")[first],
                         load_traces(probe / "traces.jsonl")[first])
        self.assertTrue(report["cases"][0]["reused"])
        self.assertNotEqual(probe, folder)

    def test_failed_only_then_resume_preserves_prior_attempts(self):
        err = api.RequestFailed("HTTP 522", 522, "ref-22")
        folder, report, sent = self.run_mock([lab.fixture("query"), err])
        self.assertEqual(len(sent), 2)
        failure, = report["cases"][1]["failures"]
        self.assertEqual((failure["http"], failure["request_id"]), (522, "ref-22"))
        self.assertTrue(failure["time"].endswith("+08:00"))
        original = (folder / "summary.json").read_bytes()
        single, retry, sent = self.run_mock(resume=folder, retry_failed=True)
        self.assertEqual(sent, [lab.ALLOW])
        self.assertEqual(retry["completed"], 2)
        self.assertEqual(retry["cases"][1]["failures"], [failure])
        self.assertIn("未请求", retry["cases"][2]["candidate"]["error"])
        self.assertEqual(original, (folder / "summary.json").read_bytes())
        final, all_six, sent = self.run_mock(resume=single)
        self.assertEqual(sent, [c[2] for c in lab.CASES[2:]])
        self.assertEqual(all_six["completed"], 6)
        self.assertEqual(all_six["cases"][1]["failures"], [failure])
        self.assertNotIn(TOKEN, (final / "summary.json").read_text(encoding="utf-8"))

    def test_legacy_522_retries_only_one_and_does_not_invent_time(self):
        folder, _, _ = self.run_mock([api.RequestFailed("HTTP 522 · 检查服务状态")])
        source = self.old_archive(folder)
        _, report, sent = self.run_mock(resume=source, retry_failed=True)
        self.assertEqual(sent, [lab.TOTAL])
        self.assertEqual(report["cases"][0]["failures"], [
            dict(http=522, time=None, request_id=None, elapsed_ms=None)])

    def test_repeated_failure_keeps_old_history(self):
        err = api.RequestFailed("HTTP 522", 522)
        path, _, _ = self.run_mock([err])
        again, report, sent = self.run_mock([err], resume=path)
        self.assertEqual(sent, [lab.TOTAL])
        self.assertEqual(len(report["cases"][0]["failures"]), 2)
        self.assertEqual(len(load_traces(again / "traces.jsonl")), 6)

    def test_complete_run_skips_all_requests_including_abstention_and_block(self):
        full, _, _ = self.run_mock()
        _, report, sent = self.run_mock(resume=full)
        self.assertEqual((report["requests"], report["reused"], sent), (0, 6, []))
        with patch.object(api, "select") as request, self.assertRaises(ValueError):
            lab.run("qiniu", resume=full, retry_failed=True, key=TOKEN, output=self.dest)
        request.assert_not_called()

    def test_wrong_source_or_changed_task_or_missing_trace_rejected(self):
        offline, _ = lab.run(output=self.dest)
        probe, summary, _ = self.run_mock(probe=True)
        with patch.object(api, "select") as send:
            for source, model in ((offline, "fixture-v1"), (probe, "different")):
                with self.assertRaises(ValueError):
                    lab.run("qiniu", key=TOKEN, model=model, resume=source)
            original = (probe / "summary.json").read_bytes()
            summary["cases"][0]["task"] = "different"
            (probe / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            with self.assertRaises(ValueError):
                lab.run("qiniu", key=TOKEN, resume=probe)
            (probe / "summary.json").write_bytes(original)
            path = probe / "traces.jsonl"
            path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:-1]), encoding="utf-8")
            with self.assertRaises(ValueError):
                restore(probe, api.DEFAULT_MODEL, lab.CASES)
            send.assert_not_called()

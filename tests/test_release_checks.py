"""Offline regressions for the v0.9 release checks. No user data or live requests."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import checkpoint
import llm_eval as lab
import qiniu_client as api
from dashboard import write_report_file

TOKEN = "sk-local-test-only"
MODEL = api.DEFAULT_MODEL


class BoundaryTests(unittest.TestCase):
    def test_cli_needs_explicit_cloud_mode(self):
        for flags in (["--q"], ["--probe"], ["--resume", "sample"], ["--retry-failed"],
                      ["--inspect", "sample", "--qiniu"], ["--inspect", "a", "--review", "b"],
                      ["--qiniu", "--json"]):
            with self.subTest(flags=flags), patch.object(sys, "argv", ["llm_eval.py", *flags]), \
                    patch.object(lab, "run") as run, patch.object(api, "select") as select, \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                lab.main()
            self.assertEqual(stop.exception.code, 2)
            run.assert_not_called()
            select.assert_not_called()

    def test_ambiguous_plans_are_rejected_before_any_tool(self):
        mixed = lab.fixture("query")
        mixed["choices"][0]["message"]["function_call"] = {"name": "other"}
        for bad in (mixed, dict(lab.fixture("export"), error="invalid"), {"choices": {}}):
            with patch.object(api, "select", return_value=bad), patch.object(lab, "Sandbox") as tools:
                with self.assertRaises(api.InvalidPlan):
                    lab.candidate("query", lab.TOTAL, "qiniu", MODEL, TOKEN)
                tools.assert_not_called()

    def test_reference_comes_only_from_valid_header(self):
        with patch("http.client.HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"_request_id": "body-id", "choices": []}).encode()
            for raw, expected in (("good.123", "good.123"), (TOKEN, None), ("SK-secret", None)):
                response.getheader.return_value = raw
                with self.assertRaises(api.InvalidPlan) as failure:
                    api.parse_plan(api.select(lab.TOTAL, MODEL, TOKEN))
                self.assertEqual(failure.exception.request_id, expected)
                self.assertNotIn(TOKEN, str(failure.exception))

    def test_timeout_transport_and_bad_body_have_distinct_safe_messages(self):
        for payload, kind in ((TimeoutError(TOKEN), "timeout"), (OSError(TOKEN), "transport"),
                              (TOKEN.encode(), "body"), (b"A" * (api.LIMIT + 1), "large"),
                              (json.dumps({"error": TOKEN}).encode(), "service")):
            with self.subTest(kind=kind), patch("http.client.HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.side_effect = [payload]
                with self.assertRaises(api.RequestFailed) as failure:
                    api.select(lab.TOTAL, MODEL, TOKEN)
                self.assertEqual(failure.exception.reason, kind)
                self.assertNotIn(TOKEN, str(failure.exception))
                connect.return_value.request.assert_called_once()
                connect.return_value.close.assert_called_once()

    def test_model_field_rejects_key_like_values(self):
        with patch("http.client.HTTPSConnection") as connect:
            with self.assertRaises(ValueError):
                api.select(lab.TOTAL, TOKEN, "different")
            with self.assertRaises(ValueError):
                checkpoint.restore("unused", TOKEN, lab.CASES)
            connect.assert_not_called()

    def test_unfinished_write_preserves_previous_report_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / "report.html"
            out.write_text("v1")
            with patch.object(Path, "replace", side_effect=OSError("full")):
                with self.assertRaises(OSError):
                    write_report_file(out, "v2")
            self.assertEqual(out.read_text(), "v1")
            self.assertEqual(list(out.parent.iterdir()), [out])
            write_report_file(out, "v2")
            self.assertEqual(out.read_text(), "v2")

    def test_directory_and_report_are_not_followed_through_file_links(self):
        with tempfile.TemporaryDirectory() as root:
            real = Path(root) / "data"
            real.write_text("original")
            try:
                (Path(root) / "summary.json").symlink_to(real)
                out = Path(root) / "report.html"
                out.symlink_to(real)
            except OSError as exc:
                self.skipTest(str(exc))
            with self.assertRaises(ValueError):
                checkpoint._read(Path(root))
            with self.assertRaises(ValueError):
                write_report_file(out, "replacement")
            self.assertEqual(real.read_text(), "original")

    def test_file_limits_apply_before_parsing(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            data = folder / "summary.json"
            with data.open("wb") as file:
                file.truncate(checkpoint.MAX_BYTES + 1)
            (folder / "traces.jsonl").write_text("empty")
            with self.assertRaises(ValueError):
                checkpoint._read(folder)
            file = folder / "oversize.zip"
            with file.open("wb") as stream:
                stream.truncate(checkpoint.MAX_ARCHIVE + 1)
            with patch.object(checkpoint, "ZipFile") as archive, self.assertRaises(ValueError):
                checkpoint._read(file)
            archive.assert_not_called()


@unittest.skipUnless(find_spec("sklearn"), "requires semantic dependencies")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)

    def simulate(self, *replies, **options):
        with patch.object(api, "select", side_effect=replies) as send:
            folder, report = lab.run("qiniu", key=TOKEN, output=self.dest, **options)
        self.assertEqual(send.call_count, len(replies))
        return folder, report

    def inspect(self, folder):
        log = io.StringIO()
        with patch.object(sys, "argv", ["llm_eval.py", "--inspect", str(folder), "--json"]), \
                patch.object(api, "select") as send, patch.object(lab.os, "getenv") as env, redirect_stdout(log):
            lab.main()
        send.assert_not_called()
        env.assert_not_called()
        return json.loads(log.getvalue())

    def test_truncation_and_bad_plan_survive_review_and_targeted_retry(self):
        truncated = lab.fixture("export")
        truncated["choices"][0]["finish_reason"] = "length"
        truncated["choices"][0]["message"]["content"] = TOKEN
        with patch("http.client.HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = "ref-123"
            response.read.return_value = json.dumps(truncated).encode()
            path, report = lab.run("qiniu", output=self.dest, key=TOKEN)
            connect.return_value.request.assert_called_once()
        self.assertEqual(report["completed"], 0)
        bad, _ = self.simulate({}, resume=path, retry_failed=True)
        next_run, report = self.simulate(lab.fixture("query"), resume=bad, retry_failed=True)
        checked, reviewed = lab.review(next_run, output=self.dest)
        events = reviewed["cases"][0]["failures"]
        self.assertEqual([e["reason"] for e in events], ["模型输出截断", "工具计划无效"])
        self.assertEqual((events[0]["http"], events[0]["request_id"]), (200, "ref-123"))
        self.assertEqual(events, report["cases"][0]["failures"])
        self.assertEqual(self.inspect(checked), dict(reused=1, pending=5, failed=0))
        for output in (path, bad, next_run, checked):
            for file in output.iterdir():
                self.assertNotIn(TOKEN, file.read_text(encoding="utf-8"))

    def test_interrupted_cloud_call_stops_then_reuses_the_first_trace(self):
        path, report = self.simulate(lab.fixture("query"), KeyboardInterrupt())
        self.assertEqual(self.inspect(path), dict(reused=1, pending=5, failed=1))
        self.assertEqual((report["completed"], report["requests"]), (1, 2))
        event, = report["cases"][1]["failures"]
        self.assertIsNone(event["http"])
        self.assertIn("未知", event["reason"])
        self.assertEqual(report["cases"][2]["candidate"], {"error": checkpoint.UNSENT})
        _, resumed = self.simulate(lab.fixture("export"), resume=path, retry_failed=True)
        self.assertEqual(resumed["cases"][0]["candidate"], report["cases"][0]["candidate"])
        self.assertEqual(resumed["completed"], 2)

    def test_completed_archive_does_not_consult_the_environment_or_network(self):
        path, _ = self.simulate(*(lab.fixture(c[0]) for c in lab.CASES))
        argv = ["llm_eval.py", "--qiniu", "--resume", str(path), "--output-dir", str(self.dest)]
        with patch.object(sys, "argv", argv), patch.object(api, "select") as send, \
                patch.object(lab.os, "getenv", wraps=lab.os.getenv) as env, redirect_stdout(io.StringIO()):
            lab.main()
        self.assertNotIn("QINIU_API_KEY", [c.args[0] for c in env.call_args_list])
        send.assert_not_called()

    def test_reject_invalid_history_or_impossible_counts_before_contact(self):
        path, report = self.simulate(api.RequestFailed("HTTP 522", 522))
        data = path / "summary.json"
        for field, value in (("reason", TOKEN), ("request_id", TOKEN), ("elapsed_ms", True),
                             ("time", "2026-02-30T12:12:12+08:00"), ("requests", 2)):
            alt = json.loads(data.read_bytes())
            if field == "requests":
                alt[field] = value
            else:
                alt["cases"][0]["failures"][0][field] = value
            with ZipFile(self.dest / "invalid.zip", "w") as z:
                z.writestr("summary.json", json.dumps(alt))
                z.write(path / "traces.jsonl", "traces.jsonl")
            with patch.object(api, "select") as send, self.assertRaises(ValueError) as failure:
                lab.run("qiniu", key=TOKEN, resume=self.dest / "invalid.zip", output=self.dest)
            send.assert_not_called()
            self.assertNotIn(TOKEN, str(failure.exception))

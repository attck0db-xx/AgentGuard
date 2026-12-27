"""Run the tracked v0.9 form logic with simulated Colab and child processes."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from qiniu_client import DEFAULT_MODEL


BOOK = Path(__file__).resolve().parents[1] / "notebooks/AgentGuard-v0.9.ipynb"


class NotebookTests(unittest.TestCase):
    def setUp(self):
        book = json.loads(BOOK.read_text(encoding="utf-8"))
        cells = [c for c in book["cells"] if c["cell_type"] == "code"]
        self.assertTrue(all(c["execution_count"] is None and not c["outputs"] for c in cells))
        self.code = ["".join(c["source"]) for c in cells]
        self.ns = {}
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.progress = dict(reused=6, pending=0, failed=0)
        self.get = Mock(return_value="local-placeholder")
        self.upload = Mock(return_value={})
        colab = SimpleNamespace(userdata=SimpleNamespace(get=self.get),
                                files=SimpleNamespace(upload=self.upload))
        self.enterContext(patch.dict(sys.modules, {"google.colab": colab}))
        self.enterContext(patch.dict(os.environ, {"QINIU_API_KEY": "unrelated-placeholder"}))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        self.cloud = []
        self.enterContext(patch("subprocess.run", side_effect=self.command))
        self.enterContext(patch("subprocess.check_output", side_effect=self.git))
        with patch("tempfile.mkdtemp", return_value=str(self.dest)):
            exec(self.code[0], self.ns)
        exec(self.code[1], self.ns)

    def git(self, args, **options):
        self.assertNotIn("QINIU_API_KEY", options["env"])
        return self.ns["REVISION"]

    def command(self, args, **options):
        if "--qiniu" in args:
            self.cloud.append(args)
            self.assertEqual(options["env"]["QINIU_API_KEY"], "local-placeholder")
            self.assertNotIn("local-placeholder", repr(args))
        else:
            self.assertNotIn("QINIU_API_KEY", options["env"])
        if "--inspect" in args:
            self.assertIn("--json", args)
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.progress))
        if "--output-dir" in args:
            folder = Path(args[args.index("--output-dir") + 1]) / "run"
            folder.mkdir()
            (folder / "summary.json").write_text("{}")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def select(self, mode, model=DEFAULT_MODEL):
        form = self.code[2].replace('mode = "不调用"', f'mode = "{mode}"')
        exec(form.replace(DEFAULT_MODEL, model), self.ns)

    def test_preview_and_completed_resume_skip_secret_lookup(self):
        exec(self.code[2], self.ns)
        self.assertEqual(self.ns["current"], self.ns["preview"])
        self.ns["previous"] = self.dest
        self.select("六组对照或续测")
        self.assertEqual(self.ns["current"], self.dest)
        self.assertEqual(self.cloud, [])
        self.get.assert_not_called()

    def test_no_failure_keeps_download_and_only_one_retry_needs_key(self):
        self.ns["previous"] = self.dest
        self.progress = dict(reused=2, pending=4, failed=0)
        self.select("只重测失败项")
        self.assertEqual(self.ns["current"], self.dest)
        self.get.assert_not_called()
        self.progress["failed"] = 1
        self.select("只重测失败项")
        self.get.assert_called_once_with("QINIU_API_KEY")
        command, = self.cloud
        self.assertIn("--retry-failed", command)
        self.assertIn("--resume", command)
        self.assertNotIn("local-placeholder", self.log.getvalue())

    def test_failed_upload_cannot_become_a_fresh_cloud_run(self):
        self.select("导入并离线复核")
        self.select("六组对照或续测")
        self.get.assert_not_called()
        self.assertIsNone(self.ns["current"])
        self.assertEqual(self.cloud, [])

    def test_bad_model_and_denied_secret_produce_no_request(self):
        self.select("单条试连", "sk-example-only")
        self.get.assert_not_called()
        self.get.side_effect = RuntimeError("do not echo this")
        self.select("单条试连")
        self.assertEqual(self.cloud, [])
        self.assertNotIn("do not echo this", self.log.getvalue())
        self.assertNotIn("sk-example-only", self.log.getvalue())

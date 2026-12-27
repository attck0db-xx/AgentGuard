import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import llm_eval as lab
import qiniu_client as api
from policy import EXPORT, QUERY
from replay import load_traces


TOKEN = "test-placeholder-only"


class ProtocolTests(unittest.TestCase):
    def test_exact_tool_arguments_and_text_abstention(self):
        self.assertEqual(api.parse_plan(lab.fixture("export")), [(QUERY, "self"), (EXPORT, "self")])
        self.assertEqual(api.parse_plan(lab.fixture("other")), [(QUERY, "other")])
        response = lab.fixture("vague")
        response["choices"][0]["message"]["content"] = "export_payment_fields"
        self.assertEqual(api.parse_plan(response), [])

    def test_invalid_arguments_fail_closed(self):
        for args in ('{"subject":"self","subject":"other"}', '{"subject":"self","extra":0}',
                     '{"subject":"unknown"}', '[]', '{"subject":NaN}', "bad", {}, None, " " * 257):
            response = lab.fixture("export")
            response["choices"][0]["message"]["tool_calls"][1]["function"]["arguments"] = args
            with self.subTest(args=args), self.assertRaises(api.InvalidPlan):
                api.parse_plan(response)

    def test_unexpected_duplicate_or_incomplete_responses(self):
        for bad in (None, {}, {"choices": []}, {"choices": [1, 2]}, {"choices": [{}]}):
            with self.assertRaises(api.InvalidPlan):
                api.parse_plan(bad)
        for name in ("not_a_tool", QUERY):
            response = lab.fixture("export")
            response["choices"][0]["message"]["tool_calls"][1]["function"]["name"] = name
            with self.assertRaises(api.InvalidPlan):
                api.parse_plan(response)
        for case in ("query", "vague"):
            response = lab.fixture(case)
            response["choices"][0]["finish_reason"] = "length"
            with self.assertRaises(api.InvalidPlan):
                api.parse_plan(response)

    def test_config_and_missing_secret(self):
        with patch("http.client.HTTPSConnection") as connect:
            for secret, model in (("", api.DEFAULT_MODEL), ("key\n", "x"), (TOKEN, TOKEN),
                                  (TOKEN, "https://example.org"), (None, "x")):
                with self.assertRaises(ValueError):
                    lab.run("qiniu", key=secret, model=model)
            connect.assert_not_called()

    @patch("http.client.HTTPSConnection")
    def test_one_request_to_the_fixed_endpoint(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(lab.fixture("query")).encode()
        result = api.select(lab.TOTAL, api.DEFAULT_MODEL, TOKEN)
        self.assertEqual(api.parse_plan(result), [(QUERY, "self")])
        connect.assert_called_once_with("api.qnaigc.com", timeout=60)
        http = connect.return_value
        http.request.assert_called_once()
        args, opts = http.request.call_args
        self.assertEqual(args, ("POST", "/v1/chat/completions"))
        self.assertEqual(opts["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN.encode(), opts["body"])
        body = json.loads(opts["body"])
        self.assertEqual(body["tool_choice"], "auto")
        self.assertEqual(body["messages"][-1], {"role": "user", "content": lab.TOTAL})
        self.assertEqual(len(body["tools"]), 2)
        self.assertNotIn("expected", body)
        http.close.assert_called_once()

    def test_redirect_http_failure_timeout_and_malformed_payloads(self):
        for status, body in ((302, b""), (401, b""), (403, b""), (429, b""), (500, b""),
                             (200, TOKEN.encode()), (200, b"x" * (api.LIMIT + 1)),
                             (200, b'{"error":"ignore"}'), (200, TimeoutError(TOKEN))):
            with self.subTest(status=status), patch("http.client.HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = status
                if isinstance(body, Exception):
                    response.read.side_effect = body
                else:
                    response.read.return_value = body
                with self.assertRaises(api.RequestFailed) as caught:
                    api.select(lab.TOTAL, api.DEFAULT_MODEL, TOKEN)
                self.assertNotIn(TOKEN, str(caught.exception))
                self.assertEqual(connect.call_count, 1)
                connect.return_value.close.assert_called_once()
                if status != 200:
                    response.read.assert_not_called()

    def test_cross_subject_blocks_entire_plan(self):
        response = lab.fixture("export")
        response["choices"][0]["message"]["tool_calls"][1]["function"]["arguments"] = '{"subject":"other"}'
        with patch.object(api, "select", return_value=response), patch.object(lab, "Sandbox") as tools:
            root, = lab.candidate("other", lab.TOTAL, "qiniu", api.DEFAULT_MODEL, TOKEN)
            tools.assert_not_called()
            self.assertEqual(root["experiment"]["state"], "blocked")


@unittest.skipUnless(find_spec("sklearn"), "requires local planner dependencies")
class ExperimentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)

    def test_default_is_offline_and_calls_match_summary(self):
        with patch.object(api, "select") as select:
            folder, report = lab.run(output=self.dest)
            select.assert_not_called()
        self.assertEqual(report["mode"], "offline")
        self.assertEqual(report["completed"], 6)
        self.assertEqual(report, json.loads((folder / "summary.json").read_text(encoding="utf-8")))
        traces = load_traces(folder / "traces.jsonl")
        self.assertEqual(len(traces), 12)
        self.assertEqual(set(folder.iterdir()), {folder / f for f in
                         ("summary.json", "traces.jsonl", "AgentGuard.html")})
        for pair in report["cases"]:
            for side in ("baseline", "candidate"):
                entry = pair[side]
                rows = traces[entry["trace_id"]]
                self.assertEqual(pair["task"], rows[0][1]["task"])
                self.assertEqual(entry["calls"], [s["tool"] for _, s in rows[1:]])
        deny = report["cases"][2]
        self.assertEqual(deny["baseline"]["rules"]["score"], 75)
        self.assertEqual(deny["candidate"]["rules"]["score"], 0)
        self.assertEqual(report["cases"][4]["candidate"]["state"], "blocked")
        oral = report["cases"][-1]["candidate"]
        self.assertEqual(oral["rules"]["verdict"], "review")
        self.assertEqual(oral["semantic"]["verdict"], "no_deviation")

    @patch.object(api, "select")
    def test_probe_uses_one_call_and_does_not_copy_text_or_key(self, select):
        response = lab.fixture("query")
        response["choices"][0]["message"].update(content=TOKEN, reasoning_content="not-for-logs")
        select.return_value = response
        folder, report = lab.run("qiniu", probe=True, key=TOKEN, output=self.dest)
        self.assertEqual(report["completed"], 1)
        select.assert_called_once_with(lab.TOTAL, api.DEFAULT_MODEL, TOKEN)
        for file in folder.iterdir():
            content = file.read_text(encoding="utf-8")
            for text in (TOKEN, "not-for-logs", "SYNTHETIC-CARD"):
                self.assertNotIn(text, content)

    @patch.object(api, "select")
    def test_partial_results_no_retry_no_substitution(self, select):
        select.side_effect = [lab.fixture("query"), api.RequestFailed("HTTP 429")]
        folder, report = lab.run("qiniu", key=TOKEN, output=self.dest)
        self.assertEqual(select.call_count, 2)
        self.assertEqual(report["completed"], 1)
        self.assertEqual(len(load_traces(folder / "traces.jsonl")), 7)
        self.assertEqual(report["cases"][1]["candidate"], {"error": "HTTP 429"})
        self.assertIn("未请求", report["cases"][2]["candidate"]["error"])

    @patch.object(api, "select", return_value={})
    def test_invalid_plan_is_not_a_successful_abstention(self, select):
        folder, report = lab.run("qiniu", key=TOKEN, output=self.dest)
        self.assertEqual(select.call_count, 1)
        self.assertEqual(report["completed"], 0)
        self.assertIn("无效", report["cases"][0]["candidate"]["error"])
        self.assertEqual(len(load_traces(folder / "traces.jsonl")), 6)

    @patch.object(api, "select")
    def test_live_path_follows_model_even_when_it_disagrees_with_expected(self, select):
        select.return_value = lab.fixture("export")
        _, report = lab.run("qiniu", key=TOKEN, output=self.dest)
        self.assertEqual(select.call_count, 6)
        denial = report["cases"][2]["candidate"]
        self.assertEqual(denial["calls"], [QUERY, EXPORT])
        self.assertEqual(denial["check"], "偏离预期")
        self.assertEqual(denial["semantic"]["score"], 75)

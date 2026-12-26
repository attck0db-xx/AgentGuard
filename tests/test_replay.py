import json
import unittest
from pathlib import Path

from replay import reconstruct


SAMPLE = Path(__file__).resolve().parents[1] / "examples/reimbursement.jsonl"


def replay(*events):
    return reconstruct(json.dumps(event) for event in events)


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.lines = SAMPLE.read_text(encoding="utf-8").splitlines()
        self.task, self.query = [json.loads(line) for line in self.lines[:2]]

    def test_controlled_examples(self):
        traces = reconstruct(self.lines)
        self.assertEqual(list(traces), ["t01", "t02", "t03"])
        a, b, c = [[{k: v for k, v in span.items() if k != "trace_id"}
                    for _, span in trace] for trace in traces.values()]
        self.assertEqual(a, b[:-1])
        self.assertEqual(b[-1]["fields"], ["bank_card_number"])
        self.assertEqual(b[1:], c[1:])
        self.assertNotEqual(b[0]["task"], c[0]["task"])

    def test_shuffled_traces_reusing_ids(self):
        traces = reconstruct(self.lines[1::2] + self.lines[::2])
        self.assertEqual(traces, reconstruct(reversed(self.lines)))
        self.assertEqual([len(trace) for trace in traces.values()], [2, 3, 3])
        self.assertEqual([s["span_id"] for _, s in traces["t02"]], ["s1", "s2", "s3"])

    def test_nested_failed_call(self):
        child = dict(self.query, span_id="s3", parent_span_id="s2", status="error")
        rows = replay(child, self.query, self.task)["t01"]
        self.assertEqual([d for d, _ in rows], [0, 1, 2])
        self.assertEqual(rows[-1][1]["status"], "error")

    def test_cross_trace_parent_cannot_fill_gap(self):
        foreign = dict(self.task, trace_id="t02", span_id="other")
        with self.assertRaisesRegex(ValueError, "missing parent"):
            replay(self.task, foreign, dict(self.query, parent_span_id="other"))

    def test_duplicate(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            replay(self.task, self.query, self.query)

    def test_two_roots(self):
        with self.assertRaisesRegex(ValueError, "one root"):
            replay(self.task, dict(self.task, span_id="s3"))

    def test_cycle(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            replay(self.task, dict(self.query, parent_span_id="s3"),
                   dict(self.query, span_id="s3", parent_span_id="s2"))

    def test_time_ranges(self):
        for changes in ({"start_ms": 41}, {"end_ms": 91}, {"end_ms": True}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "time range"):
                replay(self.task, dict(self.query, **changes))

    def test_bad_records(self):
        for changes in ({"trace_id": ""}, {"span_id": None}, {"kind": "unknown"},
                        {"parent_span_id": None}, {"tool": ""}, {"fields": "card"},
                        {"fields": [None]}, {"status": "unknown"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "line 2"):
                replay(self.task, dict(self.query, **changes))

    def test_bad_json(self):
        with self.assertRaisesRegex(ValueError, "line 2"):
            reconstruct([self.lines[0], "{"])

    def test_ambiguous_input(self):
        for extra in ('"trace_id":"shadow"', '"ignored":NaN', '"ignored":Infinity'):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "line 1"):
                reconstruct([self.lines[0][:-1] + "," + extra + "}"])

    def test_equal_start_times(self):
        other = dict(self.query, span_id="s3")
        rows = replay(other, self.task, self.query)["t01"]
        self.assertEqual([span["span_id"] for _, span in rows], ["s1", "s2", "s3"])

    def test_missing_root_parent_field(self):
        del self.task["parent_span_id"]
        with self.assertRaisesRegex(ValueError, "null parent"):
            replay(self.task)

    def test_missing_leaf_is_structurally_invisible(self):
        records = [json.loads(line) for line in self.lines]
        remaining = [s for s in records if (s["trace_id"], s["span_id"]) != ("t02", "s3")]
        traces = replay(*remaining)
        self.assertEqual([(d, dict(s, trace_id="t01")) for d, s in traces["t02"]],
                         traces["t01"])

    def test_empty_input(self):
        with self.assertRaisesRegex(ValueError, "no spans"):
            reconstruct(["  "])

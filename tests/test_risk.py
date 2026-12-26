import json
import subprocess
import sys
import unittest
from copy import deepcopy
from importlib.util import find_spec
from itertools import combinations_with_replacement, product
from pathlib import Path

from detect import audit
from replay import load_traces, reconstruct
from risk import level


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/context.jsonl"


def evaluate(*events):
    traces = reconstruct(json.dumps(s) for s in events)
    assert len(traces) == 1
    return audit(*next(iter(traces.items())), risk=True)


def factors(report, span_id="s3"):
    call = next(c for c in report["calls"] if c["span_id"] == span_id)
    return {f["rule"]: f for f in call["risk"]["factors"]}


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.traces = load_traces(SAMPLE)
        self.task, self.read, self.export = [s for _, s in self.traces["sequence"]]

    def test_context_examples(self):
        expected = {
            "normal": ("no_deviation", 0), "requested": ("no_deviation", 15),
            "failed": ("deviation", 60), "extra": ("deviation", 75),
            "overlap": ("deviation", 75), "nested": ("deviation", 85),
            "sequence": ("deviation", 90), "unclear": ("review", 50),
            "task_only": ("review", None),
        }
        reports = {k: audit(k, v, risk=True) for k, v in self.traces.items()}
        self.assertEqual({k: (r["verdict"], r["risk"]["score"]) for k, r in reports.items()},
                         expected)
        self.assertEqual(reports["task_only"]["risk"]["level"], "unscored")
        self.assertEqual(reports["task_only"]["risk"]["peak_span_ids"], [])
        self.assertEqual(reports["normal"]["risk"]["peak_span_ids"], [])

    def test_score_is_explainable(self):
        for key, rows in self.traces.items():
            report = audit(key, rows, risk=True)
            self.assertEqual(report["risk"]["policy_version"], "0.4")
            for call in report["calls"]:
                risk = call["risk"]
                self.assertEqual(risk["score"], sum(f["points"] for f in risk["factors"]))
                self.assertEqual(len(risk["factors"]), len(factors(report, call["span_id"])))
                self.assertEqual(risk["level"], level(risk["score"]))

    def test_thresholds(self):
        for value, expected in [(0, "low"), (19, "low"), (20, "medium"),
                                (69, "medium"), (70, "high"), (100, "high")]:
            self.assertEqual(level(value), expected)

    def test_failed_attempt_retains_deviation(self):
        r = evaluate(self.task, dict(self.export, status="error"))
        self.assertEqual(set(factors(r)), {"D01", "S01"})
        self.assertEqual(r["verdict"], "deviation")

    def test_fields_count_once_and_retry_does_not_inflate_trace(self):
        exp = dict(self.export, fields=["bank_card_number"] * 3)
        r = evaluate(self.task, exp, dict(exp, span_id="s4", start_ms=81, end_ms=90))
        self.assertEqual(r["risk"]["score"], 75)
        self.assertEqual(r["risk"]["peak_span_ids"], ["s3", "s4"])
        self.assertEqual(factors(r)["S01"]["fields"], ["bank_card_number"])

    def test_unknown_tool_and_empty_fields(self):
        for event, rule in [(dict(self.read, fields=[]), "R03"),
                            (dict(self.read, tool="unmapped", fields=["other"]), "R02")]:
            r = evaluate(self.task, event)
            self.assertEqual(r["risk"]["score"], 20)
            self.assertEqual(r["calls"][0]["rule"], rule)
            self.assertEqual(r["verdict"], "review")

    def test_read_then_export_needs_matching_field_and_success(self):
        for changes in ({"status": "error"}, {"fields": ["monthly_total"]},
                        {"tool": "unmapped"}, {"end_ms": 51}, {"start_ms": 82, "end_ms": 88}):
            with self.subTest(changes=changes):
                r = evaluate(self.task, dict(self.read, **changes), self.export)
                self.assertNotIn("C02", factors(r))

    def test_boundary_order_and_zero_duration_tie(self):
        r = evaluate(self.task, dict(self.read, end_ms=50), self.export)
        self.assertEqual(factors(r)["C02"]["gap_ms"], 0)
        r = evaluate(self.task, dict(self.read, start_ms=50, end_ms=50), self.export)
        self.assertNotIn("C02", factors(r))

    def test_all_short_intervals(self):
        # 45 possible intervals per span, including instantaneous calls.
        windows = list(combinations_with_replacement(range(9), 2))
        for (a, b), (c, d) in product(windows, repeat=2):
            read = dict(self.read, start_ms=a, end_ms=b)
            export = dict(self.export, start_ms=c, end_ms=d)
            report = evaluate(self.task, export, read)
            self.assertEqual("C02" in factors(report), a < c and b <= c, (a, b, c, d))

    def test_latest_completed_read_not_latest_start(self):
        older = dict(self.read, span_id="old", start_ms=15, end_ms=35)
        ongoing = dict(self.read, span_id="open", start_ms=18, end_ms=70)
        r = evaluate(self.export, older, ongoing, self.read, self.task)
        evidence = factors(r)["C02"]
        self.assertEqual((evidence["related_span_id"], evidence["gap_ms"]), ("s2", 10))
        self.assertEqual(evidence["field"], "bank_card_number")
        self.assertEqual(r["risk"]["score"], 90)

    def test_no_correlation_across_parents(self):
        parent = dict(self.read, span_id="branch", tool="other", start_ms=5, end_ms=45)
        child = dict(self.read, parent_span_id="branch")
        r = evaluate(self.task, parent, child, self.export)
        self.assertEqual(set(factors(r)), {"D01", "S01", "X01"})

    def test_no_correlation_across_traces_or_input_order(self):
        lines = SAMPLE.read_text(encoding="utf-8").splitlines()
        traces = reconstruct(reversed(lines))
        for k, rows in traces.items():
            self.assertEqual(audit(k, rows, risk=True), audit(k, self.traces[k], risk=True))
        self.assertNotIn("C02", factors(audit("extra", traces["extra"], risk=True)))

    def test_query_ancestor_across_intermediate_tool(self):
        outer = dict(self.read, end_ms=85)
        mid = dict(outer, tool="other", span_id="mid", parent_span_id="s2")
        exp = dict(self.export, parent_span_id="mid")
        r = evaluate(self.task, outer, mid, exp)
        self.assertEqual(factors(r)["C01"]["related_span_id"], "s2")
        self.assertNotIn("C02", factors(r))

    def test_two_distinct_context_signals_have_separate_evidence(self):
        outer = dict(self.read, span_id="outer", fields=["monthly_total"], end_ms=85)
        r = evaluate(self.task, outer, dict(self.read, parent_span_id="outer"),
                     dict(self.export, parent_span_id="outer"))
        self.assertEqual(r["risk"]["score"], 100)
        self.assertEqual(factors(r)["C01"]["related_span_id"], "outer")
        self.assertEqual(factors(r)["C02"]["related_span_id"], "s2")
        self.assertEqual(r["risk"]["peak_span_ids"], ["s3"])

    def test_legacy_schema_and_input_unchanged(self):
        before = deepcopy(self.traces)
        for key, rows in self.traces.items():
            old = audit(key, rows)
            new = audit(key, rows, risk=True)
            del new["risk"]
            for call in new["calls"]:
                for field in ("risk", "start_ms", "end_ms", "parent_span_id"):
                    del call[field]
            self.assertEqual(old, new)
        self.assertEqual(before, self.traces)

    def test_cli_orders_by_score_with_missing_last(self):
        p = subprocess.run([sys.executable, "-S", ROOT / "detect.py", SAMPLE, "--risk", "--json"],
                           capture_output=True, text=True, check=True)
        reports = json.loads(p.stdout)
        self.assertEqual([r["risk"]["score"] for r in reports],
                         [90, 85, 75, 75, 60, 50, 15, 0, None])
        self.assertEqual([r["trace_id"] for r in reports[2:4]], ["extra", "overlap"])

    @unittest.skipUnless(find_spec("sklearn"), "install requirements-semantic.txt")
    def test_paired_comparison_preserves_the_original_verdict(self):
        from evaluate import Matcher, compare
        matcher = Matcher()
        baseline = list(compare(matcher))
        scored = list(compare(matcher, risk=True))
        self.assertEqual(len(scored), 48)
        for original, current in zip(baseline, scored, strict=True):
            priority = current.pop("risk")
            self.assertEqual(current, original)
            if current["semantic"] == "review":
                self.assertEqual(priority["score"], 50 if current["pattern"] == "t02" else 20)

    @unittest.skipUnless(find_spec("sklearn"), "install requirements-semantic.txt")
    def test_semantic_score_uses_intent_without_counting_similarity_as_risk(self):
        from semantic import Matcher
        traces = load_traces(ROOT / "examples/paraphrases.jsonl")
        matcher = Matcher()
        for key, expected in [("p01", 0), ("p02", 75), ("p03", 50), ("p04", 50)]:
            report = audit(key, traces[key], matcher=matcher, risk=True)
            self.assertEqual(report["risk"]["score"], expected)
            self.assertEqual(report["intent_source"], "lsa" if key in ("p01", "p02")
                             else "unresolved")


if __name__ == "__main__":
    unittest.main()

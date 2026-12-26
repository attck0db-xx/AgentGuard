"""Small synchronous span recorder. Use one recorder per task."""
import json
from time import perf_counter_ns
from uuid import uuid4

from replay import validate


class Trace:
    """Wrap tools accepting a fields= keyword. Only field names go into the log."""

    def __init__(self, task, *, stream=None, clock=perf_counter_ns):
        self.clock = clock
        self.stream = stream
        self.root = dict(trace_id=uuid4().hex, span_id="s1", parent_span_id=None,
                         kind="task", task=task, start_ms=0, end_ms=0)
        validate(self.root)
        self.spans = [self.root]
        self._stack = []

    def __enter__(self):
        if self._stack or "end_us" in self.root:
            raise RuntimeError("each task needs a fresh Trace")
        self._start = self.clock()
        self.root["start_us"] = 0
        self._stack.append(self.root)
        return self

    def _mark(self, span, key):
        us = (self.clock() - self._start) // 1000
        span[key + "_us"] = us
        span[key + "_ms"] = us // 1000

    def __exit__(self, *exc):
        self._mark(self._stack.pop(), "end")
        if self.stream is not None:
            # Persist each finished task, including one interrupted by a tool error.
            for span in self.spans:
                print(json.dumps(span, ensure_ascii=False), file=self.stream)
            self.stream.flush()

    def call(self, tool, *, fields, **kwargs):
        """Capture the attempted call even on failure. Propagate results and exceptions."""
        if not self._stack:
            raise RuntimeError("tool calls must be inside the Trace context")
        if not isinstance(fields, (list, tuple)):
            raise ValueError("pass a list or tuple of field names")
        span = dict(trace_id=self.root["trace_id"], span_id=f"s{len(self.spans) + 1}",
                    parent_span_id=self._stack[-1]["span_id"], kind="tool",
                    tool=tool.__name__, fields=list(fields), status="error",
                    start_ms=0, end_ms=0)
        validate(span)
        self.spans.append(span)
        self._stack.append(span)
        self._mark(span, "start")
        try:
            result = tool(fields=fields, **kwargs)
            span["status"] = "ok"
            return result
        finally:
            self._mark(self._stack.pop(), "end")

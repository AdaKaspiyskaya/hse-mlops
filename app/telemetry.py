import time
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def configure():
    provider = TracerProvider(resource=Resource.create({"service.name": "nimbusdesk-agent"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


class RequestTrace:
    def __init__(self, request_id, config):
        self.started = time.perf_counter()
        self.data = {"request_id": request_id, "config": config, "events": [], "llm": [],
                     "first_text_seconds": None, "total_seconds": None, "tool_calls": 0}

    def event(self, stage, **details):
        self.data["events"].append({"stage": stage, "elapsed_seconds": time.perf_counter() - self.started, **details})

    @contextmanager
    def span(self, name):
        start = time.perf_counter()
        with trace.get_tracer("nimbusdesk").start_as_current_span(name) as span:
            span.set_attribute("request.id", self.data["request_id"])
            span.set_attribute("config.version", self.data["config"]["version"])
            self.data["trace_id"] = format(span.get_span_context().trace_id, "032x")
            try:
                yield span
            except BaseException as exc:
                self.event(name, status="error", error_type=type(exc).__name__, duration_seconds=time.perf_counter() - start)
                raise
            else:
                self.event(name, status="ok", duration_seconds=time.perf_counter() - start)

    def first_text(self):
        if self.data["first_text_seconds"] is None:
            self.data["first_text_seconds"] = time.perf_counter() - self.started

    def finish(self, state):
        self.data["state"] = state
        self.data["total_seconds"] = time.perf_counter() - self.started
        calls = self.data["llm"]
        self.data["llm_calls"] = len(calls)
        self.data["input_tokens"] = sum(c.get("input_tokens", 0) for c in calls)
        self.data["output_tokens"] = sum(c.get("output_tokens", 0) for c in calls)
        costs = [c.get("cost") for c in calls]
        self.data["cost"] = sum(costs) if costs and all(c is not None for c in costs) else None
        self.data["cost_unavailable_reason"] = None if self.data["cost"] is not None else "No configured monetary price or usage unavailable"
        return self.data

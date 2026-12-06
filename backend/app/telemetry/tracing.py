from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
import time
from typing import Iterator

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult


class JsonlSpanExporter(SpanExporter):
    """Lightweight OTel exporter that writes spans to a local JSONL file."""

    def __init__(self, file_path: Path) -> None:
        self._file_path = file_path
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        self.exported_spans: list[dict] = []

    def export(self, spans: list[ReadableSpan]) -> SpanExportResult:  # type: ignore[override]
        with self._file_path.open("a", encoding="utf-8") as fh:
            for span in spans:
                ctx = span.get_span_context()
                duration_ms = 0.0
                if span.end_time is not None and span.start_time is not None:
                    duration_ms = round((span.end_time - span.start_time) / 1_000_000, 3)
                record = {
                    "name": span.name,
                    "trace_id": format(ctx.trace_id, "032x") if ctx else "",
                    "span_id": format(ctx.span_id, "016x") if ctx else "",
                    "duration_ms": duration_ms,
                    "attributes": dict(span.attributes or {}),
                }
                self.exported_spans.append(record)
                fh.write(json.dumps(record) + "\n")
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


_TRACE_FILE = Path(__file__).resolve().parent.parent.parent / "traces.jsonl"
_EXPORTER = JsonlSpanExporter(_TRACE_FILE)
_PROVIDER = TracerProvider(resource=Resource.create({"service.name": "guardrails-engine"}))
_PROVIDER.add_span_processor(SimpleSpanProcessor(_EXPORTER))
trace.set_tracer_provider(_PROVIDER)

tracer = trace.get_tracer("guardrails.engine")


def get_exported_spans() -> list[dict]:
    """Return in-memory list of exported OTel spans (useful for tests & diagnostics)."""
    return _EXPORTER.exported_spans


def clear_exported_spans() -> None:
    _EXPORTER.exported_spans.clear()


@dataclass
class StageRecorder:
    """Records per-stage millisecond timings while emitting OpenTelemetry spans."""

    timings_ms: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def stage(self, name: str, **attributes: str | int | float | bool) -> Iterator[None]:
        t0 = time.perf_counter()
        with tracer.start_as_current_span(name) as span:
            for k, v in attributes.items():
                span.set_attribute(k, v)
            try:
                yield
            finally:
                elapsed = round((time.perf_counter() - t0) * 1000, 2)
                span.set_attribute("duration_ms", elapsed)
                self.timings_ms[name] = round(self.timings_ms.get(name, 0.0) + elapsed, 2)

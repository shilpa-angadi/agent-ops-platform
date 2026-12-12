"""Tracing: every agent step becomes a span.

Spans go to a local JSONL file by default. When Langfuse credentials are set, the
same spans are also sent to a (self-hosted) Langfuse instance.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Protocol


@dataclass
class Span:
    trace_id: str
    name: str
    kind: str
    input: Any = None
    output: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    duration_ms: float = 0.0


class Sink(Protocol):
    def span(self, span: Span) -> AbstractContextManager[None]: ...


class JsonlSink:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @contextmanager
    def span(self, span: Span) -> Iterator[None]:
        try:
            yield
        finally:
            with self._lock, self.path.open("a") as fh:
                fh.write(json.dumps(span.__dict__, default=str) + "\n")


class MemorySink:
    def __init__(self) -> None:
        self.spans: list[Span] = []

    @contextmanager
    def span(self, span: Span) -> Iterator[None]:
        try:
            yield
        finally:
            self.spans.append(span)


class LangfuseSink:
    """Mirrors spans to Langfuse. Imported lazily so the SDK stays optional."""

    _TYPES: ClassVar[dict[str, str]] = {"llm": "generation", "tool": "tool", "agent": "agent", "guardrail": "guardrail"}

    def __init__(self, host: str, public_key: str, secret_key: str) -> None:
        from langfuse import Langfuse

        self.client = Langfuse(host=host, public_key=public_key, secret_key=secret_key)

    @contextmanager
    def span(self, span: Span) -> Iterator[None]:
        as_type: Any = self._TYPES.get(span.kind, "span")
        with self.client.start_as_current_observation(name=span.name, as_type=as_type, input=span.input) as obs:
            try:
                yield
            finally:
                obs.update(output=span.output, metadata=span.metadata, level="ERROR" if span.error else "DEFAULT")


class Tracer:
    def __init__(self, *sinks: Sink) -> None:
        self.sinks = sinks

    @contextmanager
    def span(self, trace_id: str, name: str, kind: str = "span", input: Any = None) -> Iterator[Span]:
        span = Span(trace_id=trace_id, name=name, kind=kind, input=input)
        start = time.perf_counter()
        with ExitStack() as stack:
            for sink in self.sinks:
                stack.enter_context(sink.span(span))
            try:
                yield span
            except Exception as exc:
                span.error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                span.duration_ms = round((time.perf_counter() - start) * 1000, 2)

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from contextlib import contextmanager
from typing import Any, Iterator

from src.config import get_settings
from src.security.guards import redact_pii

logger = logging.getLogger("ecommerce_agent")

_TRACER: Any = None
_LOCK = threading.Lock()

# Lightweight thread-safe Prometheus metric registries (zero extra dependency overhead)
_COUNTERS: dict[str, dict[tuple[str, ...], float]] = defaultdict(lambda: defaultdict(float))
_SUMS: dict[str, dict[tuple[str, ...], float]] = defaultdict(lambda: defaultdict(float))
_COUNTS: dict[str, dict[tuple[str, ...], int]] = defaultdict(lambda: defaultdict(int))

_METRIC_META: dict[str, tuple[str, list[str]]] = {
    "agent_requests_total": ("Total support requests handled by the agent", ["intent", "mode", "prompt_version", "status"]),
    "agent_request_latency_seconds": ("Total request latency in seconds", ["intent", "mode"]),
    "agent_tool_calls_total": ("Total tool calls executed", ["tool", "role", "status"]),
    "agent_llm_tokens_total": ("Total LLM tokens consumed", ["provider", "model", "token_type"]),
    "agent_guard_triggers_total": ("Total input/output security guard triggers", ["guard_type", "risk_level"]),
    "agent_escalations_total": ("Total escalations to human specialists", ["severity"]),
    "agent_approvals_total": ("Total HITL approval requests created", ["action_type"]),
    "agent_confidence": ("Agent confidence score observations", ["intent"]),
}


def init_telemetry() -> None:
    """Initialize OpenTelemetry tracer exporting to OTel Collector (fails softly if offline)."""
    global _TRACER
    settings = get_settings()
    if not settings.otel_enabled:
        _TRACER = None
        return

    try:
        from opentelemetry import _logs, trace
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        resource = Resource.create({"service.name": settings.otel_service_name})

        # Traces -> OTel Collector -> Tempo
        tracer_provider = TracerProvider(resource=resource)
        trace_exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint, insecure=True)
        tracer_provider.add_span_processor(BatchSpanProcessor(trace_exporter))
        trace.set_tracer_provider(tracer_provider)
        _TRACER = trace.get_tracer(settings.otel_service_name)

        # Logs -> OTel Collector -> Loki
        logger_provider = LoggerProvider(resource=resource)
        log_exporter = OTLPLogExporter(endpoint=settings.otel_exporter_otlp_endpoint, insecure=True)
        logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
        _logs.set_logger_provider(logger_provider)
        otel_handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)
        logger.addHandler(otel_handler)
        logger.setLevel(logging.INFO)
    except Exception as exc:
        logger.warning("OpenTelemetry initialization skipped: %s", exc)
        _TRACER = None


def _safe_attr(value: Any) -> str | int | float | bool:
    if isinstance(value, (int, float, bool)):
        return value
    return redact_pii(str(value))[:250]


@contextmanager
def start_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """Start an OTel span with automatic PII redaction on all attributes."""
    if _TRACER is None:
        yield None
        return

    with _TRACER.start_as_current_span(name) as span:
        if attributes:
            for k, v in attributes.items():
                span.set_attribute(k, _safe_attr(v))
        yield span


def inc_counter(name: str, labels: tuple[str, ...], amount: float = 1.0) -> None:
    with _LOCK:
        _COUNTERS[name][labels] += amount


def observe_summary(name: str, labels: tuple[str, ...], value: float) -> None:
    with _LOCK:
        _SUMS[name][labels] += float(value)
        _COUNTS[name][labels] += 1


def _fmt_labels(label_names: list[str], values: tuple[str, ...]) -> str:
    pairs = [f'{k}="{str(v).replace(chr(34), chr(39))}"' for k, v in zip(label_names, values)]
    return "{" + ",".join(pairs) + "}" if pairs else ""


def render_prometheus_metrics() -> str:
    """Render all metrics in Prometheus text exposition format 0.0.4."""
    lines: list[str] = []
    with _LOCK:
        for metric_name, (help_text, label_names) in _METRIC_META.items():
            if metric_name in _COUNTERS:
                lines.append(f"# HELP {metric_name} {help_text}")
                lines.append(f"# TYPE {metric_name} counter")
                for labels, value in sorted(_COUNTERS[metric_name].items()):
                    lines.append(f"{metric_name}{_fmt_labels(label_names, labels)} {value}")
            elif metric_name in _SUMS:
                lines.append(f"# HELP {metric_name} {help_text}")
                lines.append(f"# TYPE {metric_name} summary")
                for labels in sorted(_SUMS[metric_name].keys()):
                    lbl = _fmt_labels(label_names, labels)
                    lines.append(f"{metric_name}_sum{lbl} {_SUMS[metric_name][labels]:.6f}")
                    lines.append(f"{metric_name}_count{lbl} {_COUNTS[metric_name][labels]}")
    return "\n".join(lines) + "\n"

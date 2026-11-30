"""
Structured logging and metrics.

- Every log line is one JSON object carrying the current request ID, so a single question can be followed
  through upload -> scan -> retrieval -> generation -> verification, even across worker threads.
- `stage()` times a pipeline step and records it both as a log event and as a metric.
- `METRICS` keeps counters and timings in memory and renders them in Prometheus text format (/metrics).
Document text and model output are never logged - only sizes, counts, timings, models and costs.
"""

import contextvars
import json
import logging
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

T = TypeVar("T")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
logger = logging.getLogger("trustrag")

# ---------------------------------------------------------------------------
# Per-request usage accumulator (P9-AC1, S1)
# ---------------------------------------------------------------------------
# Each ask/upload request starts a fresh accumulator via start_usage().
# call_claude() increments it on every model call.  service.ask/upload reads it
# via read_usage() after the pipeline finishes and attaches it to the result.
# Using a ContextVar mirrors the request_id_var pattern and means worker threads
# that inherit the context (see in_current_context) accumulate into the same bag.


class _UsageAccumulator:
    """Mutable bag of per-request call and token totals.

    Thread-safe: upload's injection scanner runs LLM batches in a ThreadPoolExecutor and passes
    this accumulator via in_current_context (copy_context shares the same object reference across
    threads), so concurrent add() calls would race without a lock.  The ask path is sequential but
    benefits from the same guard with no measurable overhead.
    """

    __slots__ = ("_lock", "cache_read_input_tokens", "calls", "input_tokens", "output_tokens")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: int = 0
        self.input_tokens: int = 0
        self.output_tokens: int = 0
        self.cache_read_input_tokens: int = 0

    def add(
        self, *, calls: int = 1, input_tokens: int = 0, output_tokens: int = 0, cache_read_input_tokens: int = 0
    ) -> None:
        with self._lock:
            self.calls += calls
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cache_read_input_tokens += cache_read_input_tokens


_usage_var: contextvars.ContextVar[_UsageAccumulator | None] = contextvars.ContextVar("request_usage", default=None)


def start_usage() -> None:
    """Reset the per-request usage accumulator for the current context.  Call once at the
    start of each ask/upload request, before any model calls."""
    _usage_var.set(_UsageAccumulator())


def record_call_usage(
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> None:
    """Accumulate one model call into the current request's usage bag.  Called from
    llm.call_claude after every successful call.  Safe to call with zeros (fake client)."""
    acc = _usage_var.get()
    if acc is not None:
        acc.add(
            calls=1,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_input_tokens=cache_read_input_tokens,
        )


def read_usage(*, cache_hit: bool = False) -> "dict[str, Any]":
    """Return a snapshot of the current request's usage as a plain dict (matches CallUsage).
    If no accumulator is active (called outside a request), returns all-zeros."""
    acc = _usage_var.get()
    if acc is None:
        return {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_hit": cache_hit,
        }
    return {
        "calls": acc.calls,
        "input_tokens": acc.input_tokens,
        "output_tokens": acc.output_tokens,
        "cache_read_input_tokens": acc.cache_read_input_tokens,
        "cache_hit": cache_hit,
    }


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "event": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        payload.update(getattr(record, "fields", {}))
        if record.exc_info:
            payload["error_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(payload, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Configure JSON logging once (safe to call repeatedly, e.g. on every Streamlit re-run)."""
    if any(getattr(h, "_trustrag", False) for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler._trustrag = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False


def new_request_id(request_id: str | None = None) -> str:
    """Start a request: use the caller's ID (e.g. from the HTTP X-Request-ID header) or create one."""
    request_id = (request_id or uuid.uuid4().hex[:12])[:64]
    request_id_var.set(request_id)
    return request_id


def event(name: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, name, extra={"fields": fields})


def in_current_context(fn: Callable[..., T]) -> Callable[..., T]:
    """Wrap a function so worker threads see the caller's request ID (threads don't inherit contextvars)."""
    context = contextvars.copy_context()
    return lambda *args, **kwargs: context.copy().run(fn, *args, **kwargs)


class Metrics:
    """Thread-safe counters and timing summaries, exported in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._timings: dict[str, list[float]] = {}  # name -> [count, total_seconds, max_seconds]

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0.0) + value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            count, total, peak = self._timings.get(name, [0.0, 0.0, 0.0])
            self._timings[name] = [count + 1, total + seconds, max(peak, seconds)]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": {
                    f"{name}{dict(labels) if labels else ''}": v for (name, labels), v in self._counters.items()
                },
                "timings": {
                    n: {"count": int(c), "avg_seconds": round(t / c, 3), "max_seconds": round(m, 3)}
                    for n, (c, t, m) in self._timings.items()
                },
            }

    def render_prometheus(self) -> str:
        lines = []
        with self._lock:
            for (name, labels), value in sorted(self._counters.items()):
                label_text = ",".join(f'{k}="{v}"' for k, v in labels)
                lines.append(f"trustrag_{name}{{{label_text}}} {value}" if label_text else f"trustrag_{name} {value}")
            for name, (count, total, peak) in sorted(self._timings.items()):
                lines += [
                    f'trustrag_stage_seconds_count{{stage="{name}"}} {int(count)}',
                    f'trustrag_stage_seconds_sum{{stage="{name}"}} {total:.6f}',
                    f'trustrag_stage_seconds_max{{stage="{name}"}} {peak:.6f}',
                ]
        return "\n".join(lines) + "\n"


METRICS = Metrics()


@contextmanager
def stage(name: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Time a pipeline stage. Callers may add result fields (counts, scores) to the yielded dict."""
    started = time.perf_counter()
    extra: dict[str, Any] = {}
    try:
        yield extra
    except Exception as error:
        seconds = time.perf_counter() - started
        METRICS.inc("stage_errors_total", stage=name)
        event(
            f"{name}.failed",
            logging.WARNING,
            duration_ms=round(seconds * 1000),
            error_type=type(error).__name__,
            **fields,
        )
        raise
    seconds = time.perf_counter() - started
    METRICS.observe(name, seconds)
    event(f"{name}.done", duration_ms=round(seconds * 1000), **fields, **extra)

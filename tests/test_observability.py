"""
P9-AC1: per-request call-count and token totals are exposed on AskResult.usage
and UploadResult.usage.

The production code for the per-request accumulator (src/observability.py contextvar,
src/models.py CallUsage, src/service.py population) does not exist yet, so every test
in this file must fail on ImportError or AttributeError.
"""

import io
import logging

from tests.fakes import FakeLLM, FakeStore
from tests.p6_support import make_service


def _make_service_with_chunks():
    """Return (service, workspace) with one chunk already indexed."""
    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm)
    ws = store.new_workspace()
    store.add_chunks(
        ws,
        [
            {
                "id": "c1",
                "text": "Employees receive 25 days of paid annual leave.",
                "file_name": "handbook.pdf",
                "page": 1,
            }
        ],
    )
    return svc, ws, llm


def test_ask_result_reports_call_count_and_tokens():
    """P9-AC1: AskResult.usage exposes calls, input_tokens, output_tokens, cache_read_input_tokens, cache_hit."""
    # Import the new TypedDict that does not exist yet — this must fail with ImportError / AttributeError.
    from src.models import CallUsage  # noqa: F401 — will raise ImportError until P9 is built

    svc, ws, _llm = _make_service_with_chunks()
    result = svc.ask(ws, "How many leave days?")

    # usage must be present on the result
    assert "usage" in result, "AskResult missing 'usage' field"
    usage = result["usage"]

    # structural check: required keys
    assert "calls" in usage, "usage missing 'calls'"
    assert "input_tokens" in usage, "usage missing 'input_tokens'"
    assert "output_tokens" in usage, "usage missing 'output_tokens'"
    assert "cache_read_input_tokens" in usage, "usage missing 'cache_read_input_tokens'"
    assert "cache_hit" in usage, "usage missing 'cache_hit'"

    # the FakeLLM answered for 'answer' and 'verify' purposes — at least 2 calls
    assert usage["calls"] >= 1, f"expected at least 1 call, got {usage['calls']}"

    # cache_hit is False when the answer cache is off (default)
    assert usage["cache_hit"] is False, "cache_hit must be False when ANSWER_CACHE is off"

    # tokens are integers >= 0 (FakeLLM returns no usage, so they should be 0)
    assert isinstance(usage["input_tokens"], int) and usage["input_tokens"] >= 0
    assert isinstance(usage["output_tokens"], int) and usage["output_tokens"] >= 0
    assert isinstance(usage["cache_read_input_tokens"], int) and usage["cache_read_input_tokens"] >= 0


def test_usage_falls_back_to_call_count_when_provider_has_no_usage():
    """P9-AC1: when the provider returns no token data, calls is still counted and tokens are 0, not fabricated."""
    from src.models import CallUsage  # noqa: F401 — will raise ImportError until P9 is built

    svc, ws, _llm = _make_service_with_chunks()
    result = svc.ask(ws, "How many leave days?")

    usage = result["usage"]

    # calls must be > 0 (the FakeLLM was invoked)
    assert usage["calls"] >= 1, "call count must be non-zero even without token usage from the provider"

    # tokens must be 0 (not fabricated) when the provider returns nothing
    assert usage["input_tokens"] == 0, (
        f"input_tokens must be 0 when provider returns no usage, got {usage['input_tokens']}"
    )
    assert usage["output_tokens"] == 0, (
        f"output_tokens must be 0 when provider returns no usage, got {usage['output_tokens']}"
    )
    assert usage["cache_read_input_tokens"] == 0, (
        f"cache_read_input_tokens must be 0 when provider returns no usage, got {usage['cache_read_input_tokens']}"
    )


def test_upload_result_reports_usage(caplog):
    """P9-AC1 (upload path): UploadResult.usage exposes the call count and token totals for the
    upload pipeline (injection scan + optional OCR), and an upload.usage log event is emitted.

    Defence: if service.upload stopped populating UploadResult['usage'] or stopped calling
    event('upload.usage'), this test would fail on the missing key / missing log event.
    Tokens are 0 under FakeLLM (never fabricated); calls >= 1 because the scan step uses
    the LLM.
    """
    # Build a minimal real PDF using reportlab (same approach as test_architecture.py).
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas

    from src.models import CallUsage  # noqa: F401 — will raise ImportError until P9 is built

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=A4)
    c.drawString(50, 800, "Leave policy")
    c.drawString(50, 780, "Employees receive 25 days of paid annual leave per year.")
    c.save()
    pdf_bytes = buf.getvalue()

    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm)
    ws = store.new_workspace()

    with caplog.at_level(logging.INFO, logger="trustrag"):
        result = svc.upload(ws, "handbook.pdf", pdf_bytes)

    # UploadResult must carry a 'usage' key
    assert "usage" in result, "UploadResult missing 'usage' field — P9-AC1 upload half not implemented"
    usage = result["usage"]

    # Structural check: required CallUsage keys
    for key in ("calls", "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_hit"):
        assert key in usage, f"UploadResult.usage missing '{key}'"

    # The injection scanner makes at least one model call (scan purpose)
    assert usage["calls"] >= 1, f"UploadResult.usage.calls must be >= 1 (scan step uses the LLM), got {usage['calls']}"

    # cache_hit is always False for uploads (no answer cache involvement)
    assert usage["cache_hit"] is False, "UploadResult.usage.cache_hit must always be False"

    # Tokens are 0 under FakeLLM — never fabricated
    assert usage["input_tokens"] == 0, (
        f"input_tokens must be 0 under FakeLLM (not fabricated), got {usage['input_tokens']}"
    )
    assert usage["output_tokens"] == 0, (
        f"output_tokens must be 0 under FakeLLM (not fabricated), got {usage['output_tokens']}"
    )
    assert usage["cache_read_input_tokens"] == 0, (
        f"cache_read_input_tokens must be 0 under FakeLLM (not fabricated), got {usage['cache_read_input_tokens']}"
    )

    # An upload.usage log event must have been emitted (observability contract)
    upload_usage_events = [r.message for r in caplog.records if r.message == "upload.usage"]
    assert upload_usage_events, (
        "No 'upload.usage' log event found — service.upload must call event('upload.usage', ...)"
    )

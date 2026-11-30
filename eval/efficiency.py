"""
Offline efficiency counter (P9-AC5, SPEC-GAP-135).

Reports calls-per-answer and tokens-per-answer over a small inline corpus using
the fake / replay LLM client supplied by the caller.  No network calls are made
and no Claude subscription quota is consumed.

Quality is not measured here — answer accuracy and trust score live in `make eval`
(a human gate).  This module only counts model calls and token usage so that any
future prompt or routing change can be shown not to increase them.

Usage::

    from tests.fakes import FakeLLM, FakeStore
    from eval import efficiency

    result = efficiency.measure_efficiency(FakeLLM(), FakeStore())
    # {"calls_per_answer": 2.0, "tokens_per_answer": 0, ...}

Tokens are always 0 when the fake / replay client returns no usage data; that is
intentional and matches the plan (p9-plan.md §1 S4): "never fabricate token numbers".
"""

from typing import Any

from src.generator import generate_answer
from src.llm import LLMClient
from src.models import Chunk
from src.verifier import verify_answer

# A minimal inline corpus: a few fact/question pairs that don't need PDF files.
# Each entry: (question, chunk_text, file_name, page).
_INLINE_CORPUS: list[tuple[str, str, str, int]] = [
    (
        "How many days of paid annual leave do full-time employees get?",
        "Full-time employees receive 25 days of paid annual leave per year, in addition to public holidays.",
        "hr_handbook.pdf",
        3,
    ),
    (
        "What is the minimum password length?",
        "Passwords must be at least 14 characters long.",
        "it_security_policy.pdf",
        1,
    ),
    (
        "What is the daily meal allowance outside Europe?",
        "The daily meal allowance is 45 EUR within Europe and 60 EUR outside Europe.",
        "travel_expense_policy.pdf",
        3,
    ),
]


def measure_efficiency(
    llm_client: LLMClient,
    store: Any,
) -> dict[str, Any]:
    """
    Run the inline corpus through the pipeline with *llm_client* as the model and return
    an efficiency summary.

    Parameters
    ----------
    llm_client:
        An ``LLMClient``-compatible callable (fake, replay, or real).  Every invocation is
        recorded in ``llm_client.calls`` when the caller passes a ``FakeLLM``.
    store:
        A ``VectorStore``-compatible object used to hold the inline chunks.  It is not
        used for retrieval here (chunks are passed directly) so a ``FakeStore()`` with no
        pre-loaded data is fine.

    Returns
    -------
    dict with keys:
        ``calls_per_answer``   – average model calls per question (float, >= 0)
        ``tokens_per_answer``  – average input+output tokens per question (float, >= 0;
                                  0 when the client returns no usage data)
        ``total_calls``        – raw call count over all questions (int)
        ``total_tokens``       – raw token count over all questions (int)
        ``questions``          – number of questions evaluated (int)
    """
    # Record how many calls the client has already made *before* this run so we count
    # only the calls made by measure_efficiency, not any earlier warm-up.
    calls_before = len(getattr(llm_client, "calls", []))

    questions_run = 0
    for question, chunk_text, file_name, page in _INLINE_CORPUS:
        chunk: Chunk = {
            "id": f"eff-{file_name}-{page}",
            "text": chunk_text,
            "file_name": file_name,
            "page": page,
        }
        chunks: list[Chunk] = [chunk]

        answer = generate_answer(question, chunks, client=llm_client)
        verify_answer(answer, chunks, client=llm_client)
        questions_run += 1

    calls_after = len(getattr(llm_client, "calls", []))
    total_calls = calls_after - calls_before

    # Token counting: if the client exposes a ``calls`` list whose entries carry
    # ``input_tokens`` / ``output_tokens`` fields (e.g. a replay client built from
    # real run data), sum them.  FakeLLM entries carry only ``purpose`` and ``prompt``,
    # so this yields 0, which is the correct fallback per plan.
    total_tokens = 0
    if hasattr(llm_client, "calls"):
        for entry in llm_client.calls[calls_before:calls_after]:
            if isinstance(entry, dict):
                total_tokens += entry.get("input_tokens", 0) + entry.get("output_tokens", 0)

    calls_per_answer: float = total_calls / questions_run if questions_run else 0.0
    tokens_per_answer: float = total_tokens / questions_run if questions_run else 0.0

    return {
        "calls_per_answer": calls_per_answer,
        "tokens_per_answer": tokens_per_answer,
        "total_calls": total_calls,
        "total_tokens": total_tokens,
        "questions": questions_run,
    }

"""
P9-AC5: offline efficiency counter reports calls-per-answer and tokens-per-answer
over the eval corpus using the fake/replay client, with no network calls.

The production code for the efficiency counter does not exist yet (not in eval/ as of P9
planning step).  This test must fail on ImportError / AttributeError until P9 is built.

Design refs (p9-plan.md §1 S4, §SPEC-GAP-135):
  - Counter reports calls_per_answer and tokens_per_answer over the existing eval corpus.
  - Uses the fake / replay client (no real Claude calls).
  - Runs as part of `make eval-free` (offline gate).
  - Quality proof (quality unchanged) stays with `make eval` (human gate).
"""

from tests.fakes import FakeLLM, FakeStore


def test_calls_per_answer_counted_offline():
    """P9-AC5: the offline efficiency counter reports calls_per_answer and tokens_per_answer
    over the eval corpus using the fake client; no network is involved."""
    # Import the not-yet-existing module that the backend / llm-eval-engineer will create.
    # Will raise ImportError until P9 is built — that is the expected failure.
    from eval import efficiency

    # The efficiency module must expose a function that:
    #   - accepts a fake LLMClient
    #   - returns a dict with at least "calls_per_answer" and "tokens_per_answer"
    #   - makes zero real network calls (the fake records every invocation)
    fake_llm = FakeLLM()
    store = FakeStore()

    result = efficiency.measure_efficiency(fake_llm, store)  # will raise AttributeError if the fn doesn't exist

    # Structural checks
    assert isinstance(result, dict), f"expected a dict, got {type(result)!r}"
    assert "calls_per_answer" in result, f"result missing 'calls_per_answer' key; got keys: {list(result.keys())}"
    assert "tokens_per_answer" in result, f"result missing 'tokens_per_answer' key; got keys: {list(result.keys())}"

    # Both metrics must be non-negative numbers
    assert isinstance(result["calls_per_answer"], (int, float)), (
        f"calls_per_answer must be a number, got {type(result['calls_per_answer'])!r}"
    )
    assert isinstance(result["tokens_per_answer"], (int, float)), (
        f"tokens_per_answer must be a number, got {type(result['tokens_per_answer'])!r}"
    )
    assert result["calls_per_answer"] >= 0, f"calls_per_answer must be >= 0, got {result['calls_per_answer']}"
    assert result["tokens_per_answer"] >= 0, f"tokens_per_answer must be >= 0, got {result['tokens_per_answer']}"

    # The fake LLM must have been called at least once (the eval corpus has questions)
    assert len(fake_llm.calls) >= 1, (
        "The efficiency counter must drive the eval corpus through the fake LLM; "
        "but fake_llm.calls is empty after measure_efficiency()"
    )

    # Verify no real network calls: the fake captures every call without hitting Claude.
    # As a proxy, assert the FakeLLM was the only client used (checked by its call log above).
    # If measure_efficiency tried to call real Claude, the test would error on a missing key /
    # refused connection, not reach this assertion.

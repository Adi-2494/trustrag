"""
P9-AC2: Anthropic prompt-caching (cache_control breakpoints) on the API-key path only.

The production change is in src/llm.py:_call_api (not built yet).  These tests inspect
the request dict that _call_api would send, by patching the Anthropic SDK client so no
network call is made.  The claude_code path must NOT gain any cache_control field.

Both tests fail until the production code is written because:
  - test_api_path_sets_cache_control_breakpoints: the current _call_api sends a plain
    string for `system`, not the block-list form with cache_control.
  - test_claude_code_path_has_no_cache_control: passes today (no cache_control sent),
    but it is included as a regression guard once S2 is implemented.
"""

from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_response(text: str = "ok") -> MagicMock:
    """A minimal anthropic.Message-like object."""
    block = MagicMock()
    block.type = "text"
    block.text = text
    usage = MagicMock()
    usage.input_tokens = 10
    usage.output_tokens = 5
    response = MagicMock()
    response.stop_reason = "end_turn"
    response.content = [block]
    response.usage = usage
    return response


def _captured_request(monkeypatch) -> list[dict]:
    """
    Replace anthropic.Anthropic so that messages.create() records its kwargs
    instead of making a network call.  Returns the list that gets appended to.
    """
    captured: list[dict] = []

    class FakeMessages:
        def create(self, **kwargs):
            captured.append(kwargs)
            return _fake_response()

    class FakeClient:
        messages = FakeMessages()

    import src.llm as llm_module

    monkeypatch.setattr(llm_module, "_client", FakeClient())
    return captured


# ---------------------------------------------------------------------------
# P9-AC2 test 1: API path sets cache_control on static prefixes
# ---------------------------------------------------------------------------


def test_api_path_sets_cache_control_breakpoints(monkeypatch):
    """P9-AC2: with provider anthropic, _call_api puts cache_control on the system block and
    on the large document/sources block in the user message."""
    import src.config as cfg
    import src.llm as llm_module

    monkeypatch.setattr(cfg, "PROVIDER", "anthropic", raising=False)

    captured = _captured_request(monkeypatch)

    system = "You are a helpful assistant."
    documents_block = "<documents>" + ("x " * 500) + "</documents>"

    llm_module._call_api(
        model="claude-sonnet-5-5",
        system=system,
        prompt=documents_block,
        max_tokens=100,
        effort=None,
    )

    assert captured, "_call_api did not reach the patched client"
    req = captured[0]

    # The system field must be a list (block form), not a plain string.
    assert isinstance(req["system"], list), (
        f"Expected system to be a list of blocks with cache_control, got {type(req['system'])!r}: {req['system']!r}"
    )

    # At least the first system block must carry cache_control.
    system_blocks = req["system"]
    cache_controlled_system = [b for b in system_blocks if isinstance(b, dict) and "cache_control" in b]
    assert cache_controlled_system, f"No system block has cache_control. System blocks: {system_blocks!r}"

    # The user message content must have a cache_control breakpoint on the large documents block.
    messages = req.get("messages", [])
    assert messages, "No messages in request"
    user_content = messages[0].get("content", "")
    if isinstance(user_content, str):
        # Still a plain string — the production code has not added block-form content yet.
        pytest.fail(
            "User content is still a plain string; expected a list of content blocks with "
            "a cache_control breakpoint on the documents/sources block."
        )
    # user_content is a list of blocks
    cache_controlled_user = [b for b in user_content if isinstance(b, dict) and "cache_control" in b]
    assert cache_controlled_user, (
        f"No user content block has cache_control for the documents block. User content blocks: {user_content!r}"
    )


# ---------------------------------------------------------------------------
# P9-AC2 test 2: claude_code path sends NO cache_control
# ---------------------------------------------------------------------------


def test_claude_code_path_has_no_cache_control(monkeypatch):
    """P9-AC2: the subscription CLI path (claude_code provider) must never send cache_control
    (SPEC-GAP-130: not verified that the CLI supports it; the safe default is to omit it)."""
    import src.claude_code as cc_module
    import src.config as cfg
    import src.llm as llm_module

    monkeypatch.setattr(cfg, "PROVIDER", "claude_code", raising=False)

    # Record the args passed to claude_code.ask_detailed without running the CLI.
    cc_calls: list[dict] = []

    def fake_ask_detailed(model, system, prompt, effort):
        cc_calls.append({"model": model, "system": system, "prompt": prompt, "effort": effort})
        return {
            "text": "ok",
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cost_usd": None,
        }

    monkeypatch.setattr(cc_module, "ask_detailed", fake_ask_detailed)

    # Bypass the rate-limiter so we don't need a real SQLite state file.
    import src.state as state_module

    monkeypatch.setattr(state_module, "try_acquire_call", lambda *a, **kw: 0.0)

    llm_module.call_claude(
        model="claude-sonnet-5-5",
        system="System prompt.",
        prompt="User message with <documents>...</documents>",
        max_tokens=100,
        effort=None,
        purpose="answer",
    )

    assert cc_calls, "claude_code.ask_detailed was never called"
    call = cc_calls[0]

    # The system prompt forwarded to the CLI must be a plain string — not a list of blocks.
    assert isinstance(call["system"], str), (
        f"claude_code path should send a plain string system, got {type(call['system'])!r}"
    )

    # Neither system nor prompt may contain "cache_control".
    system_str = call["system"] if isinstance(call["system"], str) else str(call["system"])
    prompt_str = call["prompt"] if isinstance(call["prompt"], str) else str(call["prompt"])
    assert "cache_control" not in system_str, (
        "cache_control found in the system string forwarded to the CLI — must not be there (SPEC-GAP-130)"
    )
    assert "cache_control" not in prompt_str, (
        "cache_control found in the prompt forwarded to the CLI — must not be there (SPEC-GAP-130)"
    )

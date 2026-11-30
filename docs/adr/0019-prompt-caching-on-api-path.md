# 0019 - Prompt caching (`cache_control`) on the API-key path only

**Status:** Accepted (P9) — approved by the human 2026-11-30

## Context
Every answer and fact-check re-sends a large, static prefix: the system prompt plus the retrieved
`<documents>` / sources block. Anthropic's prompt caching (`cache_control: {"type": "ephemeral"}`) can mark that
prefix once and reuse it on subsequent calls at a large discount on input tokens, with no change to the model's
output. The P9 goal is to reduce tokens and calls on the subscription (`claude_code`) deployment, which is
flat-rate (no dollar bill); but the main deployment reaches Claude through the **Claude Code CLI subprocess**
(`src/claude_code.py`), not the SDK.

Verified: `cache_control` is not used anywhere today (`grep` of `src/`, `api/`). The SDK path builds its request
in `src/llm.py:_call_api` with a plain `system` string. The CLI path (`src/claude_code.py`) already *reads*
`cache_read_input_tokens` / `cache_creation_input_tokens` from the CLI's usage, so usage is observable there —
but whether `cache_control` can be *sent in* through `claude -p --input-format stream-json` is **not verified**
(SPEC-GAP-130).

## Decision
Add `cache_control` breakpoints on the static prefix (system prompt, and the large document/sources block) in
`src/llm.py:_call_api` **only** — i.e. for providers `anthropic` and `bedrock`. Return the cache-read token count
alongside the usual usage. **Do not** change `src/claude_code.py`: the subscription CLI path is left exactly as
is until SPEC-GAP-130 is resolved. Prompt caching is therefore an API-key-provider optimization in P9; it does not
help the subscription deployment unless the CLI is later shown to accept `cache_control`.

## Consequences
- API-key deployments (`anthropic`/`bedrock`) get a large input-token reduction on repeated-context calls, with
  identical outputs — a near-zero-risk win.
- The subscription (`claude_code`) deployment — the P8 private cloud, the main P9 target — gets **no token saving
  from this ADR**; its token/call wins come from the answer cache (ADR 0020) and from monitoring.
- No threat-model change: breakpoints sit on the app's own static system prompt; document content stays
  tag-wrapped and escaped (`src/generator.format_context`, `src/safety.escape_for_prompt`); outputs are unchanged.
- `_PRICES` in `src/llm.py` is cost-reporting only; refining cache read/write pricing is optional (SPEC-GAP-137)
  and gates nothing.

## Evidence
To be produced at build/verify: a unit test shows `_call_api` sets `cache_control` on the prefix for the API path
and that the `claude_code` path has none; `make eval` (human gate) shows unchanged answer and trust quality.
Token-saving numbers are measured, not claimed. **Not verified** at proposal time: CLI `cache_control` support
(SPEC-GAP-130), real token deltas.

### As built (P9)

Implemented in `src/llm.py`: `_build_cached_blocks(system, prompt)` converts the system prompt and user content to
Anthropic block form and sets a `cache_control: {"type": "ephemeral"}` breakpoint on the static prefix; `_call_api`
uses it for the `anthropic` / `bedrock` providers and returns `cache_read_input_tokens` from `response.usage`
alongside input/output tokens. The `claude_code` path in `call_claude` never calls `_call_api`, so the subscription
CLI is unchanged (SPEC-GAP-130 still open — assume NO). Tests: `tests/test_llm_caching.py`
(`test_api_path_sets_cache_control_breakpoints`, `test_claude_code_path_has_no_cache_control`). Real token-saving
deltas still require a `make eval` run (human gate) and are not asserted here.

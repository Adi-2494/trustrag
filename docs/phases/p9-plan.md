# P9 plan: token and model-call efficiency

Status: **DRAFT** — architecture step only. No application code, no `THREAT_MODEL.md` edits, no git commands.
Draft ADR(s) are Status: Proposed. Awaiting the human gate.

## 0. Framing (confirmed by the human at a gate, 2026-11-17)

The deployment this phase targets is the P8 **private single-user cloud**: the owner's own Claude subscription
through the `claude_code` provider (ADR 0016, ADR 0007). That path is **flat-rate: there is no per-token dollar
bill.** Therefore the P9 goal is **not** "reduce a dollar figure."

**P9 goal:** reduce the number of tokens and the number of model calls per answer and per upload, so the app stays
within the subscription's usage / rate limits and answers faster, **with zero regression to answer quality or to
trust-score quality**, and with no regression to the v1.0 baseline contract (B1–B9: answer only from documents,
cite every fact `[file, p.N]`, claim-by-claim trust score, fail-closed injection scan, workspace isolation).

Recorded as SPEC-GAP-129.

### Sources read for this plan (read-only)

- `CLAUDE.md`; `docs/SPEC.md` (B1–B9, P5–P8); `docs/SPEC-GAPS.md` (001–128, especially 007, 008, 010, 102, 122);
  `docs/adr/README.md`; ADRs `0001-sonnet-for-answers-haiku-for-checks.md`,
  `0006-hybrid-retrieval-fixed-chunks-rerank-off.md`, `0007`, `0016` (via README row + SPEC-GAP-102).
- Code, read in full: `src/llm.py`, `src/claude_code.py`, `src/observability.py`, `src/verifier.py`,
  `src/generator.py`, `src/retrieval.py`, `src/injection_scanner.py`, `src/service.py`, `src/state.py`,
  `src/config.py`, `src/models.py`.
- `docs/phases/p8-plan.md` (head, for format); `tests/` listing.

### Facts verified in the code (with file:line)

- **Model routing is already built.** `src/config.py:38` `MODELS` maps each provider to `answer`/`checker`
  models and efforts; `ANSWER_MODEL`/`CHECKER_MODEL` (`src/config.py:58–61`) are the only place model ids live.
  Sonnet answers, Haiku checks/rerank (ADR 0001). **Routing is DONE.**
- **The fact-check is already one call per answer.** `src/verifier.py:71 _verify` makes a single
  `call_claude_json(... purpose="verify")` that splits the answer into claims AND checks every claim in that one
  call (prompt `VERIFY_SYSTEM_PROMPT`, `src/verifier.py:21`). There is **no per-claim loop**. The module
  docstring (`src/verifier.py:4`) says so: "One Haiku call ... checks every claim at once." **Call-consolidation
  of the fact-check is DONE.**
- **The scanner already batches** 10 chunks per Haiku call (`src/config.py:161 SCAN_BATCH_SIZE = 10`;
  `src/injection_scanner.py:167 _llm_scan_batch` = "ONE Haiku call"), runs batches in parallel, and **already
  caches results** by `(prompt version, file hash, chunk id)` in SQLite (`src/injection_scanner.py:206 _cache_key`,
  `:222 state.cache_get_many`, `:251 state.cache_set_many`). **Scan batching + caching is DONE.**
- **Prompt caching (`cache_control`) is NOT used.** `grep cache_control src/ api/` → nothing (verified). The API
  path builds its request at `src/llm.py:100 _call_api` with a plain `system` string and `messages`, no
  `cache_control` breakpoints.
- **The Claude Code CLI path DOES return usage, including cache fields.** `src/claude_code.py:119–127` reads
  `usage.input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `output_tokens`, and
  `total_cost_usd` from the CLI's `result` JSON. So on the subscription path, **token usage and call cost are
  already available per call.** What is **not verified** is whether `cache_control` can be *expressed* on the way
  *in* through the CLI (`claude -p --input-format stream-json`): the input message is `{"type":"user",...}`
  (`src/claude_code.py:65`) and no `system`/`cache_control` breakpoint is passed. See SPEC-GAP-130.
- **Monitoring already records tokens and calls — per purpose and globally, not per request.**
  `src/llm.py:177–181` increments `llm_calls_total{purpose,model}`, `llm_input_tokens_total{purpose}`,
  `llm_output_tokens_total{purpose}`, `llm_cost_usd_total{purpose}`, and times `llm_<purpose>`;
  `src/llm.py:59 get_call_count()` is a process-wide call counter. The logged `llm.call` event
  (`src/llm.py:182`) carries `input_tokens`/`output_tokens`/`cost_usd`/`duration_ms` per call. What is **missing**
  is a **per-request (per-answer / per-upload) aggregate** of call-count and tokens exposed on the result and in
  one summary log line. That is the in-scope monitoring work.
- **A namespaced result cache already exists and is the right primitive for a safe answer cache.**
  `src/state.py:129 cache_get_many(namespace, keys)` / `:146 cache_set_many(namespace, items)` store JSON values
  keyed by `(namespace, key)` in SQLite (local) or Postgres (server, 24 h TTL — `config.SERVER_CACHE_TTL_HOURS`).
  The scanner uses namespace `"scan"`. An answer cache can use a new namespace with **no new dependency and no new
  interface** (satisfies CLAUDE.md §3 — prefer a new implementation behind an existing seam).

---

## 1. Scope

Each item cites the lever from the human's request and the SPEC id it maps to (new acceptance criteria P9-AC1..AC6
drafted in `docs/SPEC.md`, section below).

**In scope**

- **S1 — Per-request efficiency monitoring (lever: monitoring; P9-AC1).** Extend `src/observability.py` and the
  `ask`/`upload` paths so each request records and logs its **model-call count and input/output token totals**,
  and `AskResult` surfaces them. Reuse the existing per-call metrics (`src/llm.py:177`). Where the `claude_code`
  CLI returns no usage, fall back to call-count only (usage may be 0; never fabricate token numbers).
  Risk-free: observability only, no behaviour change. (SPEC-GAP-131: exact fields.)
- **S2 — Prompt caching on the API-key path only (lever: prompt optimization / prompt caching; P9-AC2).** Add
  Anthropic `cache_control` breakpoints on the large, repeated prefixes (the system prompt and the
  `<documents>` block for `answer`; the sources block for `verify`; the scanner system prompt) **only in
  `src/llm.py:_call_api`** (providers `anthropic`/`bedrock`). This is a near-zero-risk ~90% input-token saving on
  cache hits and does **not** change outputs. **It does nothing for the `claude_code` subscription path** unless
  SPEC-GAP-130 resolves that `cache_control` is expressible through the CLI; until then, P9-AC2 is scoped to
  API-key providers and `claude_code` is explicitly out of its scope. (ADR P9-A; SPEC-GAP-130.)
- **S3 — SAFE, scoped, opt-in answer cache (lever: semantic caching; P9-AC3, P9-AC4).** A conservative answer
  cache that is **exact-match only** (normalized question), **scoped per `(workspace, document-set version)`**,
  **invalidated on any upload / delete / clear**, **off by default** (`ANSWER_CACHE=false`), reusing the existing
  `state.cache_*` seam (new namespace `"answer"`). No embedding-similarity match in P9 (that is the dangerous
  variant — deferred, SPEC-GAP-132). A cache hit returns the previously computed `answer` **and** its stored
  `verification`, so the trust score is never dropped. This is the only item with a THREAT_MODEL delta (section 4).
  (ADR P9-A; SPEC-GAP-132, -133, -134.)
- **S4 — Efficiency eval harness, offline (lever: monitoring / proof; P9-AC5).** Add an offline (`make eval-free`)
  counter that reports **calls-per-answer and tokens-per-answer** on the existing eval corpus using the fake /
  replay client, so any future prompt or routing change can be shown to not increase call-count, and so S2/S3
  wins are measurable. No network. The answer-/trust-quality proof that S1–S3 did not regress quality comes from
  the existing `make eval` (human gate) run unchanged. (SPEC-GAP-135.)

**Out of scope (explicitly not built in P9)**

- Moving any `answer` work to Haiku, or any change to `ANSWER_MODEL`/`CHECKER_MODEL`/efforts — pushing work to a
  cheaper model risks answer or trust quality and would need an ADR amending 0001 plus `make eval` proof. Routing
  stays exactly as ADR 0001.
- The **Batches API** (50% off, async up to 24 h). It is API-key-only and async, a wrong fit for interactive Q&A,
  and irrelevant to the subscription. Noted only as an optional **eval-only** (`make eval`) future item under
  API-key providers; **not** part of the interactive path. (SPEC-GAP-136.)
- **Embedding-similarity ("fuzzy") semantic caching** — deferred as the dangerous variant (cross-question bleed,
  wrong-answer serving). SPEC-GAP-132.
- Any change to retrieval `TOP_K`, chunk size, hybrid/RRF, or turning the reranker on/off (ADR 0006 stands).
  The reranker, when `RERANK=true`, already adds one Haiku call per question; P9 does not change its default
  (off) and does not remove it. If anything, S4 makes its call-cost visible.
- New runtime dependencies. The answer cache reuses `state.cache_*`; no new store. (A new dependency would need an
  ADR **and** a human gate for lock regeneration.)
- Any `THREAT_MODEL.md` or ADR *status* edit in this step (deltas are listed in section 4; ADRs are Proposed).

---

## 2. Design

### 2.1 Data-model / interface changes (`src/models.py`)

The `LLMClient` **Protocol does not change.** It already returns `str`; per-call usage is already captured inside
`src/llm.py:call_claude` via `METRICS` and the `llm.call` event. Surfacing per-request usage is done by reading a
per-request accumulator, not by changing the protocol (so fakes and the replay client keep working unchanged).

Proposed additive TypedDict (surfaced on `AskResult`; names are SPEC-GAP-131, conservative draft):

```python
class CallUsage(TypedDict):
    calls: int  # model calls made serving this request
    input_tokens: int  # summed over those calls (0 when the provider returns no usage)
    output_tokens: int
    cache_read_input_tokens: int  # 0 unless prompt caching hit (API path) or CLI reports it
    cache_hit: bool  # S3 answer-cache hit for this request (False when caching is off)
```

- `AskResult` (`src/models.py:84`) gains `usage: CallUsage` (additive; existing fields unchanged — B7/API schema
  stays backward-compatible because it is a new optional-at-read field; see SPEC-GAP-131 for whether it is
  `NotRequired`).
- `UploadResult` MAY gain the same `usage` (upload makes scan + OCR calls). Draft: yes, additive. SPEC-GAP-131.

How it is populated (no protocol change): a `contextvars`-based per-request accumulator in `src/observability.py`
(same pattern as `request_id_var`, `src/observability.py:24`). `src/llm.py:call_claude` adds `tokens_in`,
`tokens_out`, `cache_read`, and `+1 call` to the current accumulator right where it already updates `METRICS`
(`src/llm.py:177`). `service.ask` / `service.upload` open and read the accumulator around the request and copy the
totals into the result and into one summary log event (`ask.usage` / `upload.usage`). This keeps all usage reads
behind the existing `LLMClient` boundary — fakes that never call Claude simply record zero calls.

### 2.2 Prompt caching on the API path (S2, `src/llm.py` only)

`_call_api` (`src/llm.py:97`) today sends `system` as a plain string. Change (API/Bedrock only) to the block form
with a cache breakpoint on the static prefix:

```python
request["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
```

and, for `answer`/`verify`/`scan`, mark the large repeated **document/sources** portion of the user content with a
second `cache_control` breakpoint. Output text extraction (`src/llm.py:132`) is unchanged; `response.usage` already
exposes `input_tokens`/`output_tokens`; the Anthropic SDK also returns `cache_read_input_tokens` /
`cache_creation_input_tokens` which `_call_api` will return alongside (mirroring what `claude_code.py:123` already
reads). **Pricing note:** `_PRICES` (`src/llm.py:27`) is cost *reporting* only and does not gate anything; cache
read/write pricing refinement is optional and NOT required for the subscription goal (SPEC-GAP-137).

No change to `claude_code.py` in S2 unless SPEC-GAP-130 resolves positively.

### 2.3 Safe answer cache (S3)

New setting `ANSWER_CACHE: bool = false` (pydantic-settings, `src/settings.py`; exposed as `config.ANSWER_CACHE`).
Cache key, built in a new small module `src/answer_cache.py` behind `state.cache_*`:

```
key = sha256( workspace_id | docset_version | normalized_question )
namespace = "answer"
value = { "answer": str, "verification": Verification, "chunks": [...], "stored_at": float }
```

- `workspace_id` scopes per workspace → **no cross-workspace / cross-account leakage** (P6/P7 isolation preserved;
  the service already authorizes before `ask`, `src/service.py:235`).
- `docset_version` is a per-workspace monotonic version (or a hash of the current file set). It is **bumped on
  every `add_chunks` / `delete_file` / `clear`** so any upload, re-index, or deletion **invalidates** every cached
  answer for that workspace → **no stale answers after re-index** (defeats the re-index hazard). Draft mechanism:
  a `docset_version` counter stored via `state.cache_*` under namespace `"docset"`, bumped in `service.upload` /
  `clear_documents` / `clear`. SPEC-GAP-133 (exact version mechanism).
- `normalized_question` = the generator's `_normalise` style lowering + whitespace squash (SPEC-GAP-134: exact
  normalization; conservative default = case-fold + collapse whitespace only, **no** synonym / stemming / semantic
  match). **Exact-match only.** No embedding similarity threshold in P9 (SPEC-GAP-132).
- A hit returns the stored `answer` **and** stored `verification`, so B3 (every non-refusal answer has a
  claim-by-claim trust score) is preserved on hits.
- Only **non-error** answers are stored. Refusals MAY be cached (cheap, and `is_refusal` is deterministic) —
  SPEC-GAP-133.
- `ANSWER_CACHE` is **forced off / ignored** unless the deployment's isolation guarantees hold; it is off by
  default so the baseline is unchanged. In P8 `private_cloud` (single user) the leakage surface is one account,
  but the per-workspace scoping still matters (one user, many workspaces, re-indexing). SPEC-GAP-133.

### 2.4 API contract changes

- `GET`/`POST` workspace endpoints in `api/main.py` are **unchanged in shape**; the `ask` response body gains an
  optional `usage` object (S1) — additive, does not break B7. No new endpoints. No status-code changes.
- No new auth, no new headers.

### 2.5 Module changes (as tasks — not created in this step)

| Module | Change | Owner |
|---|---|---|
| `src/observability.py` | per-request usage accumulator (contextvar), summary helper | backend |
| `src/llm.py` | push per-call usage into accumulator; API-path `cache_control` (S2); return cache-read tokens | backend |
| `src/models.py` | `CallUsage` TypedDict; `usage` on `AskResult` (and maybe `UploadResult`) | backend |
| `src/service.py` | read accumulator into result + `ask.usage`/`upload.usage` log; bump `docset_version` on write; consult answer cache (S3) | backend |
| `src/answer_cache.py` (new) | key building, get/put via `state.cache_*`, normalization | backend |
| `src/settings.py`, `src/config.py` | `ANSWER_CACHE` setting + constant | backend |
| `eval/…` | offline calls-per-answer / tokens-per-answer counter (S4) | llm-eval-engineer |
| `docker-compose*.yml`, `.env.example` | document `ANSWER_CACHE` (default false) | devops |

---

## 3. Acceptance criteria → test mapping

(Criteria P9-AC1..AC6 drafted in `docs/SPEC.md`. Tests are to be written by qa-engineer, test-first.)

| Criterion | Test file | Test name (to write) |
|---|---|---|
| P9-AC1 `ask`/`upload` record call-count + tokens per request; fall back to call-count when usage absent | `tests/test_observability.py` (new) | `test_ask_result_reports_call_count_and_tokens`; `test_usage_falls_back_to_call_count_when_provider_has_no_usage` |
| P9-AC2 API-path requests set `cache_control` on the static prefix; subscription path unchanged | `tests/test_llm_caching.py` (new) | `test_api_path_sets_cache_control_breakpoints`; `test_claude_code_path_has_no_cache_control` |
| P9-AC3 answer cache is exact-match, per-workspace, returns stored verification; off by default | `tests/test_answer_cache.py` (new) | `test_exact_repeat_question_is_served_from_cache_with_trust_score`; `test_disabled_by_default_makes_no_change` |
| P9-AC4 answer cache is invalidated by upload / delete / clear; never serves across workspaces | `tests/test_answer_cache.py` | `test_reindex_invalidates_cached_answer`; `test_cache_never_crosses_workspace_or_account` |
| P9-AC5 offline efficiency counter reports calls/answer and tokens/answer with no network | `tests/test_eval_efficiency.py` (new) | `test_calls_per_answer_counted_offline` |
| P9-AC6 no regression to B1–B9 and to answer/trust quality | existing `tests/test_pipeline.py`, `tests/test_verifier.py`, `tests/test_security.py`; `make eval` (human gate) | existing suites stay green; `make eval` shows no quality regression vs `eval/results/RESULTS.md` |

---

## 4. Threat-model delta (LISTED here, applied in a later step with its regression test)

Only **S3 (answer cache)** has a security surface. Proposed new THREAT_MODEL rows:

| # | New attack / risk | Control | Regression test |
|---|---|---|---|
| T-P9-1 | **Cross-workspace / cross-account answer leakage** via the cache | Cache key includes `workspace_id`; service authorizes the workspace before any cache read (`service._authorize`); key never built from question alone | `test_cache_never_crosses_workspace_or_account` |
| T-P9-2 | **Stale answer after re-index / document change** (user re-uploads a corrected doc, old answer served) | `docset_version` bumped on every `add_chunks`/`delete_file`/`clear`; version is part of the key, so the old entry is unreachable | `test_reindex_invalidates_cached_answer` |
| T-P9-3 | **Trust-score stripping** (a cached answer served without its fact-check) | The cached value stores and returns the full `Verification`; a hit returns answer+verification atomically; refusals carry `trust_score=None` as today | `test_cached_hit_carries_verification` |
| T-P9-4 | **Injection via a cached-then-poisoned source** (chunk passes scan at cache time, document re-indexed with an attack) | Covered by T-P9-2: re-index bumps the version and invalidates; scan still runs on every upload (B4 unchanged) | reuse `test_reindex_invalidates_cached_answer` |
| T-P9-5 | **Cache as an oracle / unbounded growth** | Cache entries carry the existing server-mode 24 h TTL (`SERVER_CACHE_TTL_HOURS`); off by default; local mode entries invalidated by version bump; no entry survives a workspace delete (tombstone + clear already wipe the store) | `test_answer_cache_respects_ttl_and_delete` |

Prompt caching (S2) has **no** new threat surface: identical output, breakpoints are on the app's own static
system prompt, and content is already tag-wrapped and escaped (`src/generator.py:27`, `src/safety.escape_for_prompt`).

---

## 5. Tasks (ordered; parallelism noted)

**Sequencing gate:** P8 (private deployment) is **planned but not yet built/committed**. P9 builds on P8's
provider / account / workspace model (the `claude_code` private-cloud path and per-workspace isolation). Therefore
**P9 BUILD must follow P8 build/merge.** P9 PLANNING (this document) is fine now.

1. **(this step)** architect: this plan, draft `docs/SPEC.md` P9 entry, draft ADR(s) Proposed, SPEC-GAPs, ADR
   README rows. — done in this change.
2. qa-engineer: write failing tests for P9-AC1..AC5 (test-first). Can start once this plan is approved; **can run
   in parallel** with task 3's design review.
3. Human gate: approve the P9 plan, ADR status, SPEC-GAP defaults, and the `ANSWER_CACHE` default (off).
4. backend: S1 monitoring (independent) ∥ llm-eval-engineer: S4 offline counter (independent) — **parallel.**
5. backend: S2 API-path prompt caching (depends on S1's usage plumbing for the cache-read field).
6. backend: S3 answer cache + `docset_version` + settings (depends on S1). qa + security-reviewer review S3's
   threat deltas.
7. code-reviewer ∥ security-reviewer on the P9 diff (security-reviewer focuses on S3). — **parallel.**
8. verifier: full gate, `make eval-free`, and request the human run `make eval` (gate) for the quality-no-regression
   proof (P9-AC6). Writes `docs/phases/p9-report.md`.

---

## 6. Human gates expected in this phase

- Approval of this plan, the two draft ADRs' move from Proposed→Accepted, and every SPEC-GAP default below.
- Approval of `ANSWER_CACHE` default = **false** (the conservative default; S3 ships off).
- **`make eval`** to prove no answer-/trust-quality regression (P9-AC6): it **uses subscription usage** and is a
  human gate (CLAUDE.md §10).
- If any lever is found to need a new dependency (none planned), that is a separate ADR **and** a lock-regeneration
  human gate.
- Resolving SPEC-GAP-130 (is `cache_control` expressible through the Claude Code CLI?) may need the human to check
  the installed CLI; until then S2 stays API-key-only.
- **Build may not start until P8 is built and merged** (sequencing gate, section 5).

---

## 7. New SPEC-GAPs (conservative defaults; full rows added to `docs/SPEC-GAPS.md`)

- **129 — P9 goal is tokens/calls, not dollars** (subscription is flat-rate). Default: optimize call-count and
  tokens-per-request with zero quality regression; no dollar target.
- **130 — Is `cache_control` expressible through the Claude Code CLI** (`claude -p --input-format stream-json`)?
  **Not verified** (no CLI here). Default: assume NO; S2 prompt caching applies to `anthropic`/`bedrock` only; the
  subscription path is unchanged. Revisit if the human confirms CLI support.
- **131 — Exact `CallUsage` fields and whether `usage` is `NotRequired` on `AskResult`/`UploadResult`.** Default:
  additive `usage` with `{calls, input_tokens, output_tokens, cache_read_input_tokens, cache_hit}`; `NotRequired`
  so B7 API schema stays backward-compatible; tokens are 0 when the provider returns none (never fabricated).
- **132 — Semantic (embedding-similarity) answer caching.** Default: **deferred**; P9 does exact-match only.
  Reasons: wrong-answer serving on merely-similar questions, cross-question bleed; the human said do not
  compromise quality.
- **133 — Answer-cache scope, default, TTL, and whether refusals are cached.** Default: off (`ANSWER_CACHE=false`);
  scoped per `(workspace, docset_version)`; server-mode 24 h TTL reused; refusals cacheable; version bump on any
  write invalidates.
- **134 — Question normalization for the cache key.** Default: case-fold + collapse whitespace only; no stemming,
  no synonym expansion, no semantic match.
- **135 — Offline efficiency counter scope.** Default: report calls-per-answer and tokens-per-answer over the
  existing eval corpus via the fake/replay client; no network; no quality claim (quality stays with `make eval`).
- **136 — Batches API.** Default: out of scope for the interactive path; noted as an optional eval-only future item
  under API-key providers only; never used for the subscription.
- **137 — Cache read/write pricing in `_PRICES`.** Default: leave `_PRICES` as cost-reporting only; refine
  cache pricing later if desired; it gates nothing and is irrelevant to the subscription goal.

---

## Summary for the manager

**Files written in this step:** `docs/phases/p9-plan.md` (this file); draft P9 section appended to `docs/SPEC.md`;
draft ADRs `docs/adr/0019-prompt-caching-on-api-path.md` and `docs/adr/0020-safe-scoped-answer-cache.md`
(both **Status: Proposed**); two rows added to `docs/adr/README.md`; SPEC-GAP rows 129–137 added to
`docs/SPEC-GAPS.md`.

**What is already done (verified in code), so NOT rebuilt:** model routing (ADR 0001, `MODELS` in `config.py`);
one-call fact-check (`verifier._verify`, no per-claim loop); scan batching + scan result caching
(`injection_scanner`, `state.cache_*`); per-call token/call metrics by purpose (`llm.py` + `observability.py`).

**What P9 adds:** per-request call/token monitoring (risk-free); API-path prompt caching (API-key providers only —
the subscription CLI path is **not verified** to accept `cache_control`, SPEC-GAP-130); a SAFE, off-by-default,
exact-match, per-workspace, version-invalidated answer cache reusing the existing cache seam (no new dependency);
an offline efficiency counter. The naive fuzzy semantic cache is **deferred** (SPEC-GAP-132).

**Decisions needing human approval:** the two draft ADRs (Proposed→Accepted); `ANSWER_CACHE` default = false;
SPEC-GAP defaults 129–137; and that **P9 BUILD waits for P8 to be built and merged**. `make eval` (subscription
usage) is required at verify for the no-regression proof and is a human gate.

**Could not verify from the code:** whether `cache_control` is expressible through the Claude Code CLI
(SPEC-GAP-130); the actual token/call savings numbers (no `make eval` run; CLAUDE.md forbids "should pass").

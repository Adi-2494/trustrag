# 0020 - Safe, scoped, off-by-default answer cache

**Status:** Accepted (P9) — approved by the human 2026-11-30

## Context
To cut model calls per answer on the flat-rate subscription deployment (P9, SPEC-GAP-129), an answer cache can
skip the `generate` + `verify` calls when the exact same question is asked again. But TrustRAG is
hallucination-aware, has per-user workspaces (P6) and re-indexable documents (P7/P8), so a naive "semantic" cache
that serves a cached answer for a merely-similar question would risk: serving a **wrong answer** for a different
question, **stale answers** after a document is re-indexed, **cross-document bleed**, and **cross-user /
cross-workspace leakage**. The human's constraint is explicit: do not compromise quality.

The codebase already has the right primitive: `src/state.py:cache_get_many` / `cache_set_many` store JSON values
keyed by `(namespace, key)` in SQLite (local) or Postgres (server, 24 h TTL), used today by the injection scanner.
This lets an answer cache reuse an existing seam with **no new dependency and no new interface** (CLAUDE.md §3).

## Decision
Add an **opt-in, off-by-default** answer cache (`ANSWER_CACHE=false`) that is:
- **Exact-match only** on a normalized question (case-fold + whitespace collapse). **No embedding-similarity
  match** (the dangerous variant is deferred, SPEC-GAP-132).
- **Scoped** per `(workspace_id, docset_version)` — so it can never cross a workspace or account, and so any
  change to the document set makes old entries unreachable.
- **Invalidated on every write**: `docset_version` for a workspace is bumped on each `add_chunks` / `delete_file`
  / `clear`, so re-indexing or deleting a document invalidates that workspace's cached answers.
- **Trust-preserving**: a hit returns the stored `answer` **and** its stored `Verification`, so every non-refusal
  answer still carries its claim-by-claim trust score (B3); a hit never drops the fact-check.

The cache uses a new namespace `"answer"` behind `state.cache_*`; no new store, no new dependency. Authorization
(`service._authorize`) runs before any cache read, as it does today before retrieval.

## Consequences
- With the default `ANSWER_CACHE=false`, behaviour is byte-for-byte the v1.0 baseline; the cache ships inert.
- When enabled, exact repeat questions in an unchanged workspace cost zero model calls while keeping the answer
  and its trust score.
- New threat-model rows (applied with their regression tests in the build step, listed in the P9 plan §4):
  cross-workspace leakage (key includes `workspace_id`), stale-after-re-index (version bump), trust-stripping
  (verification stored and returned), poisoned-source-after-re-index (version bump + scan on every upload),
  cache-as-oracle / growth (TTL + version invalidation + delete wipes the store).
- Server mode inherits the existing 24 h cache TTL; local mode relies on the version bump for freshness.

## Evidence
To be produced at build/verify: tests for exact-repeat hit with trust score, re-index invalidation,
no-cross-workspace, trust carried on hit, TTL/delete behaviour; `make eval` (human gate) shows no quality
regression. **Not verified** at proposal time: real call-count reduction (measured at verify, not claimed).

### As built (P9)

Implemented in `src/answer_cache.py` behind the existing `state.cache_*` seam (namespaces `"answer"` and `"docset"`),
with the setting `ANSWER_CACHE` (`src/settings.py` → `config.ANSWER_CACHE`, default `false`). `_cache_key` is
`sha256(workspace_id \x00 docset_version \x00 normalised_question)`; `_normalise` is case-fold + whitespace collapse
only (no fuzzy match, SPEC-GAP-132/134). `bump_docset_version(workspace_id)` increments the per-workspace counter and
is called by `TrustRAGService.upload`, `clear_documents` and `clear`; `service.ask` consults the cache only when
`config.ANSWER_CACHE` is on, authorises first (`_authorize` before any cache read), and on a hit returns the stored
answer with its stored `Verification` and `cache_hit=True` at zero model calls. Tests: `tests/test_answer_cache.py`
(exact-repeat hit with trust score, re-index invalidation, no-cross-workspace/account, trust carried on hit,
off-by-default no-op). Real call-count reduction still requires `make eval` (human gate) and is not asserted here.

Two residuals are **accepted in writing** (2026-11-30), no code change needed:

- **Local-mode entries are not physically reclaimed** (SPEC-GAP-145): after a `bump_docset_version` the old
  SQLite `answer` rows become key-unreachable (the key includes `docset_version`) so they are never served, but the
  rows remain in the database. Accepted because the cache is off by default and bounded by workspaces × distinct
  questions; version-unreachability guarantees no stale answer is served. Server mode already reclaims via the 24 h
  TTL in `state_postgres`. A future local-mode purge sweep would belong here and in THREAT_MODEL "Not defended
  against"; none is added in P9.
- **`bump_docset_version` is a non-atomic read-modify-write** (SPEC-GAP-144): two concurrent uploads to the same
  workspace could read the same version and both write the same next value, so one bump is lost. Accepted for the
  single-user / single-container P8 private cloud: any bump — even a duplicate — still moves all cached keys off the
  current version, so T-P9-1 (no cross-workspace) and T-P9-2 (no stale after re-index) hold regardless. `src/state.py`
  is unchanged; this mirrors the admin-CLI race accepted in SPEC-GAP-128.

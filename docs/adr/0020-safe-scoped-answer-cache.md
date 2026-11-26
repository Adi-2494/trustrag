# 0020 - Safe, scoped, off-by-default answer cache

**Status:** Proposed (P9)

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

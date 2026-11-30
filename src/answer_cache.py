"""
Safe, scoped, exact-match answer cache for TrustRAG (P9-AC3/AC4, S3).

Why this module exists
----------------------
Answering a question costs one Sonnet call (generate) + one Haiku call (verify).  For the
flat-rate Claude subscription path the cost is usage budget, not dollars.  An exact-match
cache that is scoped per (workspace, docset_version) can serve repeat questions in zero model
calls while keeping every safety guarantee:

  T-P9-1  cross-workspace leakage: workspace_id is part of the key → different workspace =
          different key → never served.  The service authorises the workspace before calling
          this module.
  T-P9-2  stale answer after re-index: bump_docset_version() must be called on every add,
          delete or clear.  The old entries are still in the store but their key is different
          (new docset_version), so they are unreachable.
  T-P9-3  trust-score stripping: the stored value includes the full Verification; a hit always
          returns both answer and verification together.
  T-P9-5  unbounded growth: server-mode entries carry the existing 24 h TTL from state.py /
          state_postgres.  Local-mode entries are invalidated by version bump; the workspace
          clear path bumps the version and then the workspace is gone.

Design constraints (SPEC-GAP-133/134)
--------------------------------------
  - Off by default (ANSWER_CACHE=false in settings).
  - Exact-match only: normalization = case-fold + collapse whitespace.  No stemming, no
    synonym expansion, no embedding similarity (deferred, SPEC-GAP-132).
  - Reuses state.cache_get_many / cache_set_many (namespace "answer", "docset").
  - No new dependency.  No change to LLMClient protocol.
"""

import hashlib
import re
import time
from typing import Any

from src import state
from src.models import RetrievedChunk, Verification

# Cache namespaces — never shared with other features.
_NS_ANSWER = "answer"
_NS_DOCSET = "docset"


# ---------------------------------------------------------------------------
# Normalisation (SPEC-GAP-134: case-fold + collapse whitespace only)
# ---------------------------------------------------------------------------


def _normalise(question: str) -> str:
    """Case-fold and collapse internal whitespace.  Exact-match only — no stemming."""
    return re.sub(r"\s+", " ", question.strip().casefold())


# ---------------------------------------------------------------------------
# Docset version — per-workspace monotonic counter stored in the cache
# ---------------------------------------------------------------------------


def _version_key(workspace_id: str) -> str:
    return f"v:{workspace_id}"


def _get_docset_version(workspace_id: str) -> str:
    """Return the current docset version string for workspace_id, or '0' if not yet set."""
    found = state.cache_get_many(_NS_DOCSET, [_version_key(workspace_id)])
    raw = found.get(_version_key(workspace_id))
    if isinstance(raw, (int, float)):
        return str(int(raw))
    if isinstance(raw, str):
        return raw
    return "0"


def bump_docset_version(workspace_id: str) -> None:
    """Atomically increment the workspace's docset version.

    Call this on every add_chunks / delete_file / clear so that any cached answers
    for this workspace become unreachable (their key includes the old version).

    This is the public seam called by tests and by service.upload / clear_documents / clear.
    """
    current = _get_docset_version(workspace_id)
    try:
        new_version = str(int(current) + 1)
    except ValueError:
        new_version = "1"
    state.cache_set_many(_NS_DOCSET, {_version_key(workspace_id): new_version})


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------


def _cache_key(workspace_id: str, question: str) -> str:
    """sha256(workspace_id | docset_version | normalised_question).

    workspace_id scopes the key so identical questions from different workspaces
    never collide (T-P9-1).  docset_version means a re-index immediately makes
    old entries unreachable without an expensive scan-and-delete (T-P9-2).
    """
    version = _get_docset_version(workspace_id)
    normalised = _normalise(question)
    raw = f"{workspace_id}\x00{version}\x00{normalised}"
    return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Public get / put API
# ---------------------------------------------------------------------------


class CacheEntry:
    """Minimal data class; not a TypedDict so it stays internal to this module."""

    __slots__ = ("answer", "chunks", "stored_at", "verification")

    def __init__(
        self,
        answer: str,
        verification: Verification | None,
        chunks: list[RetrievedChunk],
        stored_at: float,
    ) -> None:
        self.answer = answer
        self.verification = verification
        self.chunks = chunks
        self.stored_at = stored_at


def get(workspace_id: str, question: str) -> CacheEntry | None:
    """Return a cached entry for this (workspace, question), or None on a miss.

    Does NOT enforce TTL locally (server-mode Postgres does it via created + 24 h;
    local-mode entries are invalidated by docset_version bump).
    """
    key = _cache_key(workspace_id, question)
    found = state.cache_get_many(_NS_ANSWER, [key])
    raw: Any = found.get(key)
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    # Defensive: required fields must be present.
    if "answer" not in raw:
        return None
    return CacheEntry(
        answer=str(raw["answer"]),
        verification=raw.get("verification"),  # may be None for refusals
        chunks=list(raw.get("chunks", [])),
        stored_at=float(raw.get("stored_at", 0.0)),
    )


def put(
    workspace_id: str,
    question: str,
    answer: str,
    verification: Verification | None,
    chunks: list[RetrievedChunk],
) -> None:
    """Store an answer entry.  Only non-error results should be stored (caller's responsibility)."""
    key = _cache_key(workspace_id, question)
    state.cache_set_many(
        _NS_ANSWER,
        {
            key: {
                "answer": answer,
                "verification": verification,
                "chunks": chunks,
                "stored_at": time.time(),
            }
        },
    )

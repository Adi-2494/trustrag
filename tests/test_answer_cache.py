"""
P9-AC3 / P9-AC4: safe, scoped, opt-in answer cache (S3).

Threat rows covered:
  T-P9-1  cross-workspace / cross-account answer leakage
  T-P9-2  stale answer after re-index / document change
  T-P9-3  trust-score stripping on a cached hit
  T-P9-5  cache as an oracle / unbounded growth (TTL + delete)

Nothing in this file exists yet:
  - src/answer_cache.py
  - config.ANSWER_CACHE
  - AskResult.usage (the cache_hit field)
Every test must fail on ImportError or AttributeError until P9 is built.

Design refs (p9-plan.md §2.3, §SPEC-GAP-133/134):
  - Cache key: sha256(workspace_id | docset_version | normalised_question)
  - Namespace: "answer"
  - Off by default (ANSWER_CACHE=false)
  - Invalidated on any add_chunks / delete_file / clear (docset_version bump)
  - Scoped per workspace — service authorises before any cache read
  - Exact-match only (case-fold + collapse whitespace normalisation)
  - Cache hit returns stored answer AND stored Verification (B3 preserved)
"""

import pytest

from tests.fakes import FakeAuthenticator, FakeLLM, FakeStore
from tests.p6_support import make_service

# ---------------------------------------------------------------------------
# Shared chunk fixture
# ---------------------------------------------------------------------------

_CHUNK = {
    "id": "c1",
    "text": "Employees receive 25 days of paid annual leave.",
    "file_name": "handbook.pdf",
    "page": 1,
}


def _service_with_chunk(monkeypatch, *, answer_cache: bool):
    """Return (service, workspace, llm) with one chunk already indexed."""
    # Import the not-yet-existing setting to cause a controlled ImportError / AttributeError.
    import src.config as cfg

    # This monkeypatch will fail to find ANSWER_CACHE until P9 is built.
    monkeypatch.setattr(cfg, "ANSWER_CACHE", answer_cache, raising=True)

    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm)
    ws = store.new_workspace()
    store.add_chunks(ws, [_CHUNK])
    return svc, ws, llm


# ---------------------------------------------------------------------------
# P9-AC3: exact-match cache; off by default
# ---------------------------------------------------------------------------


def test_exact_repeat_question_is_served_from_cache_with_trust_score(monkeypatch):
    """P9-AC3: with ANSWER_CACHE=true, the second identical question is served from the cache,
    makes zero model calls, and the returned verification (trust score) equals the first call's."""
    svc, ws, llm = _service_with_chunk(monkeypatch, answer_cache=True)

    question = "How many leave days do employees get?"

    # First ask — goes to the model
    first = svc.ask(ws, question)
    calls_after_first = len(llm.calls)

    # Second ask — identical question, same workspace: must be a cache hit
    second = svc.ask(ws, question)
    calls_after_second = len(llm.calls)

    assert calls_after_second == calls_after_first, (
        f"Second ask should make zero model calls (cache hit), "
        f"but llm.calls grew from {calls_after_first} to {calls_after_second}"
    )

    # Answer text must be identical
    assert second["answer"] == first["answer"], "Cached answer text differs from the original"

    # Verification (trust score) must be preserved — B3 must hold on cache hits
    assert second["verification"] is not None, "verification must not be None on a cache hit"
    assert second["verification"]["trust_score"] == first["verification"]["trust_score"], (
        "Trust score differs between original and cached result"
    )

    # The usage field must report cache_hit=True
    assert second.get("usage", {}).get("cache_hit") is True, (
        "usage.cache_hit must be True for a served-from-cache result"
    )


def test_disabled_by_default_makes_no_change(monkeypatch):
    """P9-AC3: default ANSWER_CACHE=false → behaviour is byte-identical to the pre-P9 baseline;
    no cache consulted, every ask goes to the model."""
    svc, ws, llm = _service_with_chunk(monkeypatch, answer_cache=False)

    question = "How many leave days do employees get?"

    # Both asks must go to the model
    svc.ask(ws, question)
    calls_after_first = len(llm.calls)
    assert calls_after_first >= 1, "first ask should use the model"

    second = svc.ask(ws, question)
    calls_after_second = len(llm.calls)

    assert calls_after_second > calls_after_first, (
        "With cache OFF, the second ask must also go to the model (more calls expected), "
        f"but llm.calls stayed at {calls_after_second}"
    )

    # cache_hit must be False (or usage absent in the baseline for backward compat,
    # but if present it must be False)
    usage = second.get("usage")
    if usage is not None:
        assert usage.get("cache_hit") is False, "cache_hit must be False when ANSWER_CACHE is off"


# ---------------------------------------------------------------------------
# P9-AC4: invalidation on re-index
# ---------------------------------------------------------------------------


def test_reindex_invalidates_cached_answer(monkeypatch):
    """P9-AC4 / T-P9-2: after svc.clear_documents (the production service seam), the cached
    answer for the same question is NOT served — a fresh model call is made instead.

    This test deliberately relies ONLY on the production service path (svc.clear_documents)
    to trigger invalidation.  It would FAIL if service.clear_documents stopped calling
    answer_cache.bump_docset_version — proving the service-side wiring is load-bearing.
    No manual ac.bump_docset_version() call is made here; the test only exercises the seam
    that production code uses.
    """
    svc, ws, llm = _service_with_chunk(monkeypatch, answer_cache=True)

    question = "How many leave days do employees get?"

    # Populate the cache
    svc.ask(ws, question)
    calls_after_prime = len(llm.calls)

    # Simulate a re-index: clear documents through the SERVICE (which must bump docset_version)
    # and add a new chunk directly to the store.
    new_chunk = {
        "id": "c2",
        "text": "Annual leave is now 30 days following the policy update.",
        "file_name": "handbook_v2.pdf",
        "page": 1,
    }
    llm.answer = "Annual leave is now 30 days [handbook_v2.pdf, p.1]."
    llm.quote = "Annual leave is now 30 days"

    # This is the PRODUCTION seam: svc.clear_documents must call answer_cache.bump_docset_version.
    # If that internal call were removed from service.py, the cached answer would still be served
    # on the next ask, and calls_after_reindex == calls_after_prime, failing the assertion below.
    svc.clear_documents(ws)
    svc.store.add_chunks(ws, [new_chunk])

    # Now ask the same question again — must NOT hit the old (invalidated) cache.
    # If clear_documents does NOT bump the version, the cache key is unchanged and the stale
    # answer is served with zero new model calls → assertion fails.
    svc.ask(ws, question)
    calls_after_reindex = len(llm.calls)

    assert calls_after_reindex > calls_after_prime, (
        "After re-index via svc.clear_documents the cache must be invalidated and the model "
        f"must be called again, but llm.calls stayed at {calls_after_reindex} (was {calls_after_prime})"
    )


def test_upload_bumps_docset_version(monkeypatch):
    """P9-AC4 / T-P9-2 (upload path): svc.upload must bump the docset version, making any
    prior cached answer unreachable.

    This test exercises the upload-path bump that the reindex test cannot reach (that test
    uses clear_documents; this one drives svc.upload directly through the service with a
    real PDF so load_pdf runs — no stubbing needed with the in-process FakeLLM + real pypdf).

    Defence: if answer_cache.bump_docset_version were removed from service.upload, the ask
    after the upload would be served from the stale cache (cache_hit=True, zero ask-phase model
    calls) and the assertions below would fail.  The upload itself makes LLM calls (scan step),
    so we compare calls AFTER upload vs AFTER the subsequent ask — not against calls_after_prime.
    """
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas

    import src.config as cfg

    monkeypatch.setattr(cfg, "ANSWER_CACHE", True, raising=True)

    # Build a minimal real PDF using reportlab (same approach as test_architecture.py).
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
    store.add_chunks(ws, [_CHUNK])

    question = "How many leave days do employees get?"

    # Prime the cache with a fresh ask
    first = svc.ask(ws, question)
    assert first.get("usage", {}).get("cache_hit") is False, "first ask must NOT be a cache hit"

    # Confirm the cache is live: second ask (before upload) must be a hit
    second = svc.ask(ws, question)
    assert second.get("usage", {}).get("cache_hit") is True, "second ask (before upload) must be a cache hit"

    # Upload a new document via the production service path.
    # svc.upload calls answer_cache.bump_docset_version internally (service.py line 281).
    # If that call is removed, the ask after upload hits the stale cache.
    svc.upload(ws, "handbook_v2.pdf", pdf_bytes)
    # Snapshot calls AFTER upload (upload itself made scan-phase LLM calls).
    calls_after_upload = len(llm.calls)
    llm.answer = "Annual leave is now 30 days [handbook_v2.pdf, p.1]."
    llm.quote = "Annual leave is now 30 days"

    # The prior cached answer must NOT be served; the model must be called in the ask phase.
    # cache_hit must be False and new model calls must have been made.
    third = svc.ask(ws, question)
    calls_after_ask = len(llm.calls)

    assert third.get("usage", {}).get("cache_hit") is False, (
        "After svc.upload the cached answer must be invalidated — cache_hit must be False. "
        "This means svc.upload is NOT bumping the docset version."
    )
    assert calls_after_ask > calls_after_upload, (
        "After svc.upload the model must be called again (not served from stale cache). "
        f"llm.calls stayed at {calls_after_ask} (was {calls_after_upload} after upload). "
        "This means svc.upload is NOT bumping the docset version."
    )


def test_cache_never_crosses_workspace_or_account(monkeypatch):
    """P9-AC4 / T-P9-1: a cached answer in workspace A is never served to workspace B,
    even with an identical question and docset content."""
    import src.config as cfg

    # Raise if ANSWER_CACHE doesn't exist yet
    monkeypatch.setattr(cfg, "ANSWER_CACHE", True, raising=True)

    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm)

    ws_a = store.new_workspace()
    ws_b = store.new_workspace()

    # Both workspaces have identical content
    for ws in (ws_a, ws_b):
        store.add_chunks(ws, [_CHUNK])

    question = "How many leave days do employees get?"

    # Populate cache for workspace A
    svc.ask(ws_a, question)
    calls_after_ws_a = len(llm.calls)

    # Ask the same question from workspace B — must NOT hit workspace A's cache
    svc.ask(ws_b, question)
    calls_after_ws_b = len(llm.calls)

    assert calls_after_ws_b > calls_after_ws_a, (
        "Workspace B should not be served from workspace A's cache. "
        f"llm.calls stayed at {calls_after_ws_b} after the workspace B ask."
    )


def test_cache_refuses_unauthorized_account_before_read(monkeypatch):
    """T-P9-1 (account-auth path): account B is refused with WorkspaceNotFound when it asks on
    account A's workspace — BEFORE any cache read or model call.

    This proves that _authorize runs BEFORE the cache lookup in service.ask (threat T-P9-1):
    a cross-account cache oracle attack is blocked at the authorization gate, not at key
    mismatch.  If _authorize were removed or moved after the cache check, account B would
    either receive A's cached answer or trigger an unexpected model call; both are caught here.
    """
    import src.config as cfg
    from src.service import WorkspaceNotFound

    monkeypatch.setattr(cfg, "ANSWER_CACHE", True, raising=True)

    # Build a service with real state (from isolated_state fixture) so workspace ownership
    # rows are written to the tmp SQLite DB and _authorize can resolve them.
    auth = FakeAuthenticator()
    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm, authenticator=auth)

    # Account A: sign up and create an owned workspace
    _principal_a, token_a = auth.add_user("alice")
    ws_a = svc.new_workspace(session=token_a)
    store.add_chunks(ws_a, [_CHUNK])

    question = "How many leave days do employees get?"

    # Prime the cache as account A
    first = svc.ask(ws_a, question, session=token_a)
    assert first.get("usage", {}).get("cache_hit") is False, "first ask must NOT be a cache hit"
    calls_after_prime = len(llm.calls)

    # Second ask by A — must be a cache hit (proves the cache is working)
    second = svc.ask(ws_a, question, session=token_a)
    assert second.get("usage", {}).get("cache_hit") is True, "second ask by A must be a cache hit"
    calls_after_second = len(llm.calls)
    assert calls_after_second == calls_after_prime, "cache hit must make zero model calls"

    # Account B: sign up (a completely separate account)
    _principal_b, token_b = auth.add_user("bob")

    # B attempts to ask on A's workspace — must be REFUSED (WorkspaceNotFound)
    # before any cache probe or model call.
    with pytest.raises(WorkspaceNotFound):
        svc.ask(ws_a, question, session=token_b)

    # No model calls must have been made for B's attempt: authorization must fire first.
    calls_after_b_attempt = len(llm.calls)
    assert calls_after_b_attempt == calls_after_second, (
        "No model calls must be made when authorization is refused — "
        "_authorize must run before the cache read (T-P9-1). "
        f"llm.calls grew from {calls_after_second} to {calls_after_b_attempt}."
    )


# ---------------------------------------------------------------------------
# T-P9-3: trust-score preservation on a cache hit
# ---------------------------------------------------------------------------


def test_cached_hit_carries_verification(monkeypatch):
    """T-P9-3: a cache hit must return the full Verification including trust_score, never None."""
    svc, ws, _llm = _service_with_chunk(monkeypatch, answer_cache=True)

    question = "What is the annual leave entitlement?"

    first = svc.ask(ws, question)
    assert first["verification"] is not None, "first ask should produce a verification"
    assert first["verification"]["trust_score"] is not None, "first ask should have a trust score"

    # Second ask = cache hit
    second = svc.ask(ws, question)

    assert second["verification"] is not None, (
        "Cache hit must carry the stored Verification — returning None would strip the trust score (T-P9-3)"
    )
    assert second["verification"]["trust_score"] == first["verification"]["trust_score"], (
        "Trust score must be identical between original and cached result"
    )
    assert second["verification"]["claims"] == first["verification"]["claims"], (
        "Claims list must be preserved on a cache hit"
    )


# ---------------------------------------------------------------------------
# T-P9-5: version bump and workspace delete invalidate the cache
# ---------------------------------------------------------------------------


def test_answer_cache_cleared_by_version_bump_and_delete(monkeypatch):
    """T-P9-5: a version bump (via svc.clear) makes prior entries unreachable (never served),
    and delete/clear wipes them from future answers.

    NOTE: local SQLite has no physical TTL — entries stay in the store but become unreachable
    because the cache key includes the docset_version; a bump changes that version so old keys
    are never matched again.  Server-mode (Postgres / Redis) has the 24 h TTL enforced at the
    storage layer; that is accepted as SPEC-GAP-145.  We do NOT assert a local time-based TTL
    here because it does not exist for the SQLite backend.
    """
    import src.config as cfg

    monkeypatch.setattr(cfg, "ANSWER_CACHE", True, raising=True)

    store = FakeStore()
    llm = FakeLLM()
    svc = make_service(store=store, llm=llm)

    ws = store.new_workspace()
    store.add_chunks(ws, [_CHUNK])

    question = "How many leave days?"

    # Populate the cache
    svc.ask(ws, question)
    calls_after_prime = len(llm.calls)

    # Verify the cache is working: second ask must be a hit (zero new calls)
    second = svc.ask(ws, question)
    assert second.get("usage", {}).get("cache_hit") is True, "second ask must be a cache hit"
    assert len(llm.calls) == calls_after_prime, "cache hit must make zero new model calls"

    # svc.clear() both tombstones the workspace (in production, with an owner) and bumps
    # the docset_version — making all prior cache entries unreachable (T-P9-2 / T-P9-5).
    # Re-create the workspace so we can ask again (workspace was wiped).
    svc.clear(ws)
    store.workspaces[ws] = {}
    store.add_chunks(ws, [_CHUNK])

    # Ask again — the old cache entry must not be served after the workspace was cleared.
    # The docset_version was bumped by svc.clear so the cache key no longer matches any
    # stored entry; the model must be called again.
    svc.ask(ws, question)
    calls_after_clear = len(llm.calls)

    assert calls_after_clear > calls_after_prime, (
        "After svc.clear(), the cached answer must be unreachable (version bump) and the "
        f"model called again. llm.calls stayed at {calls_after_clear} (was {calls_after_prime})."
    )

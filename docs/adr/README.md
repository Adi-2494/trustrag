# Architecture Decision Records

Short records of significant decisions: the context, the decision, its consequences, and the evidence.
New decisions get the next number; superseded records are kept and marked as such.

| # | Decision | Status |
|---|---|---|
| [0001](0001-sonnet-for-answers-haiku-for-checks.md) | Claude Sonnet writes answers; Claude Haiku does fact-checking, scanning and OCR | Accepted |
| [0002](0002-fail-closed-when-ai-check-unavailable.md) | Fail closed when the AI scanner can't check a chunk | Accepted |
| [0003](0003-chromadb-over-pgvector.md) | Embedded ChromaDB with local embeddings, behind a `VectorStore` interface | Accepted |
| [0004](0004-typeddict-domain-models.md) | Domain models as `TypedDict`s | Accepted |
| [0005](0005-sqlite-for-shared-state.md) | SQLite (WAL) for caches and the rate limit instead of Redis | Accepted |
| [0006](0006-hybrid-retrieval-fixed-chunks-rerank-off.md) | Hybrid retrieval, fixed 800-character chunks, reranker off by default | Accepted |
| [0007](0007-subscription-mode-for-local-use.md) | Claude subscription (via Claude Code) for local use; API key for deployments | Accepted |
| [0008](0008-escalate-ai-medium-verdicts.md) | AI "suspicious" verdicts of MEDIUM or above count as HIGH | Accepted |
| [0009](0009-public-benchmark-data-handling.md) | Public benchmark data: downloaded once, hash-verified, JSON only, never vendored | Accepted |
| [0010](0010-eval-history-jsonl-and-static-trend-report.md) | Eval history as append-only JSON Lines; static Markdown trend report | Accepted |
| [0011](0011-local-password-accounts-and-server-side-sessions.md) | Local password accounts (stdlib scrypt), hashed server-side sessions, rate-limited timing-safe login, behind one `Authenticator` interface | Accepted |
| [0012](0012-workspace-ownership-and-retention.md) | Workspace ownership in SQLite (tombstoned on delete), distinct `acct_` collections, authorisation always on in the service, account workspaces exempt from 24 h cleanup | Accepted |
| [0013](0013-pgvector-vector-store-opt-in.md) | Opt-in pgvector `VectorStore` (same in-process MiniLM embeddings, exact cosine search) for multi-host; amends 0003, ChromaDB stays default | Accepted |
| [0014](0014-redis-for-shared-counters-and-caches.md) | Opt-in Redis-protocol backend (Valkey 9.1.3, BSD-3-Clause; redis-py client) for the call limit and login rate limit (Redis clock, string replies), caches in Postgres with a 24 h TTL, behind the unchanged `src/state.py` functions; fail closed; amends 0005, SQLite stays default | Accepted |
| [0015](0015-postgres-for-durable-account-state-in-server-mode.md) | In server mode, accounts, sessions, ownership and tombstones live in Postgres (not Redis), each P6 guarantee one transaction; amends 0005 and 0012 (SPEC-GAP-062) | Accepted |
| [0016](0016-subscription-in-private-single-user-cloud-mode.md) | `DEPLOYMENT_MODE` (`local` default, `private_cloud`): `private_cloud` allows the owner's subscription only with Tailscale SSO, exactly one enabled account and local backends; no multi-user or public cloud mode in P8 (a future one must use an API key and refuse `claude_code`); amends 0007 | Accepted |
| [0017](0017-tailscale-serve-for-https-and-sso.md) | HTTPS and SSO through `tailscale serve` (Tailscale on the host, VM tagged `tag:trustrag`): one trusted identity header, exactly one allowed login mapped to an admin-created P6 account via `start_session`, app-level security headers and strict `Origin` check | Accepted |
| [0018](0018-single-vm-oracle-always-free-deployment.md) | Reference cloud deployment: one Oracle Always Free Ampere A1 VM, one UI container (`st.App` under uvicorn) on `127.0.0.1:7861`, settings in `.env.cloud`, local ChromaDB + SQLite, secrets as root-managed files (not OCI Vault), manual backups | Accepted |
| [0019](0019-prompt-caching-on-api-path.md) | Prompt caching (`cache_control`) on the API-key path only (`anthropic`/`bedrock`) in `src/llm.py`; the Claude Code CLI subscription path is unchanged until CLI support is verified (SPEC-GAP-130); identical outputs, no threat-model change | Accepted (P9) |
| [0020](0020-safe-scoped-answer-cache.md) | Safe, off-by-default answer cache (`ANSWER_CACHE=false`): exact-match, scoped per `(workspace, docset_version)`, invalidated on every upload/delete/clear, returns the stored answer with its trust score; reuses `state.cache_*`, no new dependency; no fuzzy/semantic match (deferred, SPEC-GAP-132) | Accepted (P9) |

# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Per-request usage monitoring (P9, S1).** Every `ask` and `upload` request now reports the total model-call count
  and input / output token totals for that request. Totals are written to the structured JSON logs as `ask.usage` and
  `upload.usage` events (`calls`, `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_hit`) and
  surfaced on `AskResult.usage` / `UploadResult.usage` (additive `NotRequired` field — the HTTP API v1 schema is
  unchanged). Token counts are 0 when the provider returns no usage data (`claude_code` CLI, fake clients); they are
  never fabricated. A `contextvars`-based per-request accumulator in `src/observability.py` feeds from each
  `call_claude` call without changing the `LLMClient` protocol.
- **Offline efficiency counter (P9, S4).** `make eval-free` now also reports calls-per-answer and tokens-per-answer
  over the existing eval corpus using the fake / replay client, so any future prompt or routing change can be shown
  not to increase call-count. No network. The existing `make eval` (human gate) remains the quality proof.
- **API-path prompt caching (P9, S2; `anthropic` / `bedrock` providers only).** `src/llm.py:_call_api` now sends the
  system prompt as a block with an Anthropic `cache_control: {"type": "ephemeral"}` breakpoint, so repeated calls
  with the same large static prefix read from Anthropic's server-side cache rather than re-sending the full prefix.
  Outputs are identical; no change to the `LLMClient` protocol. The `claude_code` subscription CLI path is
  unchanged — `cache_control` is not expressed through the CLI until SPEC-GAP-130 is resolved.
- **Safe, off-by-default exact-match answer cache (P9, S3; `ANSWER_CACHE=false`).** A new module `src/answer_cache.py`
  caches answers per `(workspace_id, docset_version, normalised_question)` using the existing `state.cache_*` seam
  (new namespace `"answer"`) with no new dependency. A cache hit returns the stored answer **and** its `Verification`
  atomically, so the trust score (B3) is preserved on every hit. The cache is invalidated on any upload, delete or
  clear by bumping a per-workspace `docset_version` counter. Off by default; server mode inherits the existing 24 h
  TTL. See ADR 0020 and README "Answer cache".
- **Threat model (P9 draft):** rows 83-87 for the answer-cache security surface; new known limits (local-mode rows
  not physically reclaimed, SPEC-GAP-145; non-atomic version bump, SPEC-GAP-144; prompt caching adds no new threat
  surface). Needs human approval at the P9 phase gate.
- No new Python dependencies in P9. The subscription path is unchanged.

- **Private single-user cloud deployment (P8, opt-in):** `DEPLOYMENT_MODE=private_cloud` deploys TrustRAG on an
  Oracle Always Free VM with HTTPS and SSO at zero extra cost. `tailscale serve` terminates TLS on the owner's
  `*.ts.net` name and injects the `Tailscale-User-Login` identity header; a new ASGI middleware
  (`src/web_security.py`) adds security headers and enforces a strict byte-exact Origin check; `src/ui_server.py`
  wraps the Streamlit app under uvicorn with the middleware and a startup lifespan that enforces the single-account
  rule; `src/sso.py` extracts and validates the identity and maps it to the one admin-created P6 account via
  `Authenticator.start_session` (SSO sessions are ordinary P6 session rows). `src/deployment.py` enforces ADR 0016
  runtime rules: forbidden environment variables, single enabled account, refusal of `streamlit run` in private mode.
  `api/main.py` refuses to start in `private_cloud`. The subscription token stays a root-managed 0400 file on the VM
  (not an environment variable). Settings (`DEPLOYMENT_MODE`, `SSO_MODE`, `SSO_ALLOWED_LOGIN`, `SSO_ACCOUNT`,
  `PUBLIC_HOSTNAME`, `SSO_DIAGNOSTICS`) are validated at startup and default to `local` / `off`, so every pre-P8
  behaviour is unchanged. No new Python dependencies. See ADRs 0016-0018 and `docs/deploy/oracle-tailscale.md`.
- `docker-compose.cloud.yml` with one `trustrag` service on a dedicated network, loopback-only port `127.0.0.1:7861`,
  uvicorn `--no-proxy-headers`, and a read-only token mount from a path outside the repo.
- `.env.cloud.example` with safe placeholder values and a comment that the token is a file, never a variable.
- Runbook `docs/deploy/oracle-tailscale.md` covering VM creation, Tailscale setup, token management, build, first
  account, serve, verification steps V1-V9 (incl. V3b, V3c), and operations (upgrade, rotation, backup, teardown).
- **Threat model (P8 draft):** rows 64-82 for cloud deployment threats; new actors (tailnet device / identity
  holder, web page in the owner's browser, cloud provider account holder); new asset (owner's tailnet identity);
  row 5 extended for private cloud; known limits updated: "Plain HTTP in local shapes; HTTPS only in the P8 cloud
  setup", "A compromised host" extended to the VM and any local process that can reach `127.0.0.1:7861`,
  "Subscription mode for other people" references ADR 0016.

- **Server mode for several API hosts (P7, opt-in):** `VECTOR_STORE=pgvector` with `STATE_BACKEND=redis`, plus
  `DATABASE_URL` and `REDIS_URL`. Documents, accounts, sessions, workspace ownership and the scan and OCR caches (24 h
  TTL) live in PostgreSQL with pgvector; rate-limit counters live in a Redis-protocol server (Valkey in compose), so
  sign-in and model-call limits are shared across hosts and fail closed when a store is down (fixed 503, never driver
  text). `docker compose --profile server up` starts Postgres, Valkey and two API containers (ports 8001 and 8002) on
  an internal network the UI cannot reach; `docker/postgres-init.sh` creates the non-superuser app role and schema on
  an empty volume. Backend URLs go in `.env.server` (template `.env.server.example`). Local mode (Chroma + SQLite)
  is the default and unchanged. No migration from local data. See ADRs 0013-0015 and README "Server mode".
- **Threat model:** rows 43-63 for server mode; rows 5, 16, 26, 27 and 42 updated; new known limits (no TLS between
  containers, passwords visible to `docker inspect`, no Redis ACL, deleted text until `VACUUM`).
- CI starts Postgres and Valkey service containers (digest-pinned) so the server-backend tests run there.
- **User accounts and persistent workspaces (P6, opt-in):** set `ACCOUNTS_ENABLED=true`. Accounts are created by the
  operator with `python -m src.accounts` (`create`, `set-password`, `disable`, `enable`, `list`); no sign-up.
  Salted scrypt passwords, bearer-token sessions (idle and absolute expiry), sign-in rate limits, per-account
  workspace caps, `/v1/auth/*` and `GET /v1/workspaces` routes, UI sign-in. Account workspaces are not deleted by the
  24 h cleanup, and an authorisation check on every workspace route returns "not found" for other people's workspaces.
  Default (`false`) keeps v1.0 behaviour. See ADRs 0011 and 0012.
- `DELETE /v1/workspaces/{id}/documents` removes a workspace's documents but keeps the workspace; the UI's "Clear all documents"
  uses it for account users (SPEC-GAP-058). `DELETE /v1/workspaces/{id}` permanently deletes an account workspace (id retired).
- **Threat model:** rows 26-42 for accounts, sessions and sign-in abuse, a new actor and asset, and new known limits.
- **Public benchmark (P5):** retrieval recall@4 and MRR on a 50-paper subset of Qasper v0.3 dev (CC BY 4.0,
  Dasigi et al. 2021), reported in `eval/results/` and the README. The subset is downloaded on demand
  (`make eval-download-qasper`), pinned by SHA-256 and checked on every load; without it the suite reports
  `skipped`. Measured: 138 answerable questions, recall@4 53%, MRR 0.36.
- **Run history and trends:** every eval run appends a line to `eval/results/history.jsonl`;
  `make eval-trend` writes `eval/results/TRENDS.md` (last 10 runs per metric).
- **Threat model:** rows 20-25 for the benchmark download and data path (ADRs 0009 and 0010). Hardening: decompressed-size
  cap before tar parsing, identity-based data-directory check, charset-validated manifest, fail-fast benchmark checks.

### Changed
- Workspace id validation now uses `fullmatch`, so an id with a trailing newline is refused (v1.0 accepted `"<hex>\n"`).
- `docker-compose.yml` runs the API with `--no-proxy-headers`; use the same flag when starting `uvicorn` yourself.
- First start with this version adds account tables to the state database and restricts `chroma_db/` to owner-only
  access (directory 0700, files 0600). **Back up `chroma_db/` first.**

### Rollback warning
Rolling back to v1.0, or setting `ACCOUNTS_ENABLED=false`, after accounts were used hides account workspaces but
does not delete them (v1.0 cleanup only removes anonymous `ws_` collections and rejects `acct-` ids). Their data stays
in `chroma_db/`.

## [1.0.0] - 2026-10-24

### Added
- **Evaluation suite** (`make eval`, `make eval-free`): a ground-truth corpus of 5 documents and 71 questions,
  retrieval metrics (recall@k, MRR), answer and citation accuracy, refusal and hallucination rates, trust score vs
  falsified answers (AUROC), a labelled 60-sample injection benchmark, and ablations. Results in `eval/results/`.
- **HTTP API** (FastAPI) with API-key auth, request IDs and `/metrics`; the Streamlit UI can run as its client
  (`TRUSTRAG_API_URL`); `docker-compose.yml` runs both.
- **Hybrid retrieval** (semantic + BM25 with reciprocal rank fusion), optional Claude Haiku reranker, and
  heading-aware chunking - each measured; defaults chosen from the results (ADR 0006).
- **Observability:** structured JSON logs with a request ID across stages and threads; per-call model, tokens,
  cost, latency and prompt version; Prometheus-format metrics.
- **Architecture:** `TrustRAGService` with injected `LLMClient` / `VectorStore` interfaces, typed domain models,
  settings validated at startup (pydantic-settings), SQLite for caches and a cross-process rate limit.
- **Engineering:** `pyproject.toml`, ruff, `mypy --strict`, pre-commit hooks (incl. gitleaks and a Trojan Source
  check), coverage gate (85%; currently 92%), Hypothesis property tests, recorded-replay integration test.
- **Docs:** `ARCHITECTURE.md`, `THREAT_MODEL.md`, `SECURITY.md`, ADRs in `docs/adr/`.

### Changed
- AI-layer "suspicious" verdicts of MEDIUM or above now count as HIGH (ADR 0008): attacks removed by the default
  policy rose from 93% to 100% with no false removals.
- Replaced `requirements.txt` with `pyproject.toml` plus hash-locked `requirements.lock` / `requirements-dev.lock`.

### Fixed
- Concurrent first use of the state database could fail with "database is locked".
- The HTTP `X-Request-ID` header now matches the request ID in the logs.
- Invisible / bidirectional characters in source files replaced with escapes.

## [0.4.0] - 2026-10-24

### Security
- Fixed all critical, high and medium findings of an internal red-team review: refusal-sentence bypass of the
  fact-check, file-name prompt injection, shared document store, network exposure and missing usage limits,
  disguised attack phrases, AI layer talked into "safe", delimiter breakout, fact-checker manipulation,
  data-leaking Markdown images, PDF bombs, token visible in `docker inspect`, split attacks, AI layer
  switch-off, user-weakened policy, unpinned dependencies. See `THREAT_MODEL.md`.
- Localhost-only binding, macOS firewall guidance, branch protection on `main`.

## [0.3.0] - 2026-10-24

### Added
- Two-layer prompt-injection scanner (rules + Claude Haiku) with a security report; demo attack PDF.
- Claude subscription mode via Claude Code (no API key); multi-architecture Docker image.

## [0.2.0] - 2026-10-24

### Added
- Claim-level fact-checker with colour-coded trust score.

## [0.1.0] - 2026-10-24

### Added
- PDF question answering with page citations, OCR for scanned PDFs, ChromaDB retrieval.

[1.0.0]: https://github.com/Adi-2494/trustrag/releases/tag/v1.0.0

# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 1.0.x | ✅ |
| < 1.0 | ❌ |

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability reporting
(**Security → Report a vulnerability** on this repository), or contact [@Adi-2494](https://github.com/Adi-2494).

Include what you found, how to reproduce it, and the impact you expect. You can expect an acknowledgement within
5 working days and a fix or mitigation plan within 30 days for confirmed issues.

## How TrustRAG handles security

- **Threat model:** [`THREAT_MODEL.md`](THREAT_MODEL.md) lists attackers, attacks, mitigations, the tests that prove
  them, and what is not defended against.
- **Secrets:** API keys and tokens are read from `.env` or a mounted secret file only; they are never logged,
  displayed, or copied into the Docker image. `.env` is git-ignored, and `gitleaks` runs as a pre-commit hook.
- **Untrusted content:** documents, file names and model output are treated as untrusted at every boundary
  (scanning, escaping inside prompts, verbatim-quote verification, safe rendering).
- **Supply chain:** dependencies are hash-locked, base images pinned by digest, CI actions pinned by commit, and
  Dependabot proposes updates weekly.
- **Defaults:** the app and the Docker examples listen on localhost only. Set `APP_PASSWORD` and/or `API_KEY`
  before exposing TrustRAG to a network.
- **Accounts (optional, `ACCOUNTS_ENABLED`):** accounts are created by the operator only (no sign-up). Passwords are
  stored as salted scrypt hashes; session tokens are 256-bit, stored only as SHA-256, accepted only in the
  `Authorization` header and expire after 2 hours idle or 24 hours. Sign-in failures look identical whatever the
  cause, and are rate limited per username, per client address and globally before any password hashing. The API
  must run with `--no-proxy-headers` (set in `docker-compose.yml`). The state database directory is owner-only.
  Users can only reach their own workspaces; anyone else gets "not found". Limits, such as targeted lockout and no
  MFA, are listed in [`THREAT_MODEL.md`](THREAT_MODEL.md).
- **Server mode (optional, P7):** the shared Postgres and Redis-protocol stores publish no ports, sit on an internal
  Docker network the UI cannot reach, use password authentication (scram-sha-256, no `trust`), and the application
  connects as a role that is not a superuser. Their URLs live in `.env.server`, read by the server API containers only.
  Rate limits are shared across hosts and fail closed when a store is down; errors never show URLs or driver text.
  Known limits (no TLS between containers, passwords visible to `docker inspect`, no Redis ACL, deleted text until
  `VACUUM`) are in [`THREAT_MODEL.md`](THREAT_MODEL.md). Keep `~/.trustrag/server-secrets` private (directory 0700).
- **Private single-user cloud mode (`DEPLOYMENT_MODE=private_cloud`, P8):** intended for the owner only, deployed on
  an Oracle Always Free VM accessed over a private Tailscale network. Security controls specific to this mode:
  - **HTTPS only.** `tailscale serve` terminates TLS on the `*.ts.net` name. There is no HTTP listener at all
    (accepted deviation SPEC-GAP-095: no redirect, just nothing on port 80). HSTS is set by the app middleware.
  - **SSO via Tailscale identity header.** `tailscale serve` injects `Tailscale-User-Login` on every request from
    tailnet devices and strips forged copies (unconfirmed at build time; must be verified in V3/V3b/V3c on the VM
    before `SSO_MODE=tailscale` is enabled). The app reads only `get_all()` — never `[]` or `.get()` — so a
    duplicate header is refused. The identity value is never logged or echoed; only the `RefusalReason` enum appears
    in logs. Login comparison is constant-time (`hmac.compare_digest` after lowercasing).
  - **Single-account rule enforced at three layers.** Static settings validation (`private_cloud` requires exactly
    one `SSO_ALLOWED_LOGIN`, one `SSO_ACCOUNT`); runtime check in the ASGI lifespan and on every SSO sign-in; admin
    CLI refusal of a second account.
  - **Strict Origin check.** `SecurityMiddleware` (ASGI, runs before Streamlit) requires the `Origin` header to be
    byte-for-byte `https://<PUBLIC_HOSTNAME>`. Any deviation — wrong case, trailing dot, explicit port, `null`,
    duplicate header, or cross-origin — returns HTTP 403 or closes the WebSocket before accepting it. The middleware
    never echoes the Origin or Host values in the response.
  - **Security headers on every response.** `Strict-Transport-Security` (1 year, no `includeSubDomains`),
    `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'`,
    `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`.
  - **Private mode must run through `src/ui_server.py`.** `app.py` refuses to render unless the in-process
    marker `deployment.SERVED_BY_UI_SERVER` is True (set only in the lifespan, not via an environment variable), so
    `streamlit run app.py` (the Dockerfile CMD) can never serve private mode without the middleware and lifespan.
  - **Forbidden environment variables.** `check_private_mode()` refuses to start if `CLAUDE_CODE_OAUTH_TOKEN`,
    `TRUSTRAG_API_URL`, or `API_KEY` are set (non-empty), and with `LLM_PROVIDER=claude_code` also
    `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN`. The token must be the mounted file; the UI must use the
    in-process service; the API does not run in private mode.
  - **API refused.** `api/main.py` refuses to start in `private_cloud`; it never reads the identity header.
  - **Token as a root-managed file.** The subscription token is `/etc/trustrag/claude_token` (0400, owned by the
    container uid, under a 0700 root directory). It is mounted read-only and never placed in an environment variable,
    compose `environment:` block, or `.env.cloud`. (Accepted deviation SPEC-GAP-104: OCI Vault is not used at $0.)
  - **Settings file separation.** Cloud settings go in `.env.cloud` (copied from `.env.cloud.example`); the
    developer's `.env` is never read by the cloud compose file. Both `.env.cloud` and `.env.*` are git- and
    docker-ignored; `*.example` files are kept.
  - **Diagnostic route gated.** `GET /_trustrag/identity` exists only when both `SSO_MODE=tailscale` and
    `SSO_DIAGNOSTICS=true`. When active, it checks shape and allow-list first; account state is revealed only to
    the allowed identity. It must be turned off (`SSO_DIAGNOSTICS=false`) after verification steps V3/V4/V9.
  - **Known accepted limits.** Any local process on the VM that can reach `127.0.0.1:7861` can forge the identity
    header (row 64 residual; "a compromised host" extended). A unix-socket target would narrow this if
    `tailscale serve` supports it (SPEC-GAP-121). Key-expiry behaviour of tagged Tailscale nodes is unconfirmed
    (SPEC-GAP-116); V9 must pass on the VM before SSO is enabled.
- **Backups:** `chroma_db/` holds vectors and the state database (accounts, sessions). In server mode back up the Postgres volume instead (`pg_dump`, see the README). In private_cloud mode back up `chroma_db/` over the tailnet as a compressed archive (0600 or encrypted on the owner's machine); `/etc/trustrag` is excluded (the token is refreshed with `claude setup-token`). Back it up before upgrading; rolling back to v1.0 hides account workspaces but does not delete them.

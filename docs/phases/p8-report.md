# P8 verification report: cloud deployment with HTTPS and SSO

- **Phase:** P8
- **Date:** 2026-11-27
- **Commit:** `5cf3bf8c24e073231cb5b3bef8b034d233846400` (git rev-parse HEAD)
- **Tree state:** UNCOMMITTED CHANGES present (all P8 build artefacts are untracked/modified; no committed baseline exists yet — this is the gate-A pre-commit run, as designed)
- **Verifier model:** claude-sonnet-4-6
- **Gate type:** Gate A (automated; gate B = VM verification V1–V9, performed by the human after committing)

---

## 1. Quality gate table

| # | Command | Result | Key output |
|---|---|---|---|
| G1 | `.venv/bin/python -m pytest -q --cov` | **FAIL** | 562 passed, 267 skipped, 0 failed; coverage 84.74% (gate requires 85%) |
| G2 | `.venv/bin/ruff check .` | **PASS** | All checks passed! |
| G3 | `.venv/bin/ruff format --check .` | **PASS** | 142 files already formatted |
| G4 | `.venv/bin/python -m mypy` | **PASS** | Success: no issues found in 32 source files |
| G5 | `.venv/bin/python scripts/check_invisible_chars.py` | **PASS** | Exit code 0, no output |
| G6 | `.venv/bin/python -m eval.run_eval --suite free` | **PASS** | Claude calls made: 0; matches baseline exactly (see section 4) |
| G7a | `docker compose build` | **NOT RUN** | Colima Docker daemon not running (`dial unix /Users/apple/.colima/default/docker.sock: no such file or directory`) |
| G7b | `docker compose -f docker-compose.cloud.yml config -q --no-env-resolution` | **PASS** | Exit code 0; file is syntactically valid |
| G7c | `docker compose -f docker-compose.cloud.yml build` | **NOT RUN** | Docker daemon unavailable (same as G7a) |

### G1 coverage detail

Coverage without server-backend services: **84.74%** — 0.26 percentage points below the 85% gate.

Root cause: `TRUSTRAG_TEST_DATABASE_URL` and `TRUSTRAG_TEST_REDIS_URL` are not set locally.
This causes 203 of 267 skips and leaves `src/pgvector_store.py` at 34% and `src/state_postgres.py` at 41%.
This is the documented behaviour from SPEC-GAP-092 (resolved 2026-11-06): "The gate is the run with the services
(CI sets them). Local developers either start the two test containers or accept that the local-only coverage number
fails."

Skips summary:
- 203 skips: `server backends not configured (TRUSTRAG_TEST_DATABASE_URL and TRUSTRAG_TEST_REDIS_URL are not both set)`
- 2 skips: `reads the SQLite state file: local backend only`
- 3 skips: `TRUSTRAG_IT_API_URLS / TRUSTRAG_IT_USERNAME / TRUSTRAG_IT_PASSWORD are not set` (integration)
- 1 skip: `not running in CI`
- 2 skips: `TRUSTRAG_TEST_APP_ROLE_URL is not set`
- 56 skips: other (parametrised server variants of local tests)

Coverage for new P8 modules (all locally-tested modules; no server backends needed):

| Module | Stmts | Miss | Cover |
|---|---|---|---|
| `src/deployment.py` | 29 | 2 | 87% |
| `src/sso.py` | 82 | 7 | 90% |
| `src/ui_server.py` | 52 | 4 | 89% |
| `src/web_security.py` | — | — | 100% (included in "10 files skipped due to complete coverage") |

`src/web_security.py` appears in the "10 files skipped due to complete coverage" group (100%).

### G7 Docker notes

The Docker client (v29.8.0) is installed but the Colima VM backend is not running. `docker compose -f docker-compose.cloud.yml config -q --no-env-resolution` validated the cloud compose file as syntactically correct with exit code 0. The `.env.cloud` file is git- and docker-ignored and absent from a fresh checkout, as expected; `config -q` without `--no-env-resolution` exits 1 with "env file .env.cloud not found", which is correct behaviour. Full `docker compose build` and `docker compose -f docker-compose.cloud.yml build` could not be run. These are deferred to the human's VM step (V8 / runbook step 8) using the gate-A commit SHA.

---

## 2. Acceptance criteria mapping

### P8-AC1: HTTPS only; HTTP redirects; security headers set

| Criterion | Test | Status | Note |
|---|---|---|---|
| Security headers on every HTTP response | `test_security_headers_on_every_http_response` | **MET** | Passes |
| HSTS has max-age, no includeSubDomains, no preload | `test_hsts_value_is_conservative` | **MET** | Passes |
| Existing headers not duplicated or overridden | `test_middleware_does_not_duplicate_existing_headers` | **MET** | Passes |
| Cross-origin HTTP refused with fixed 403 | `test_cross_origin_http_request_is_refused_with_fixed_403` | **MET** | Passes |
| Cross-origin WebSocket closed before accept | `test_cross_origin_websocket_is_closed_before_accept` | **MET** | Passes |
| Same-origin and Origin-less requests pass | `test_same_origin_and_origin_less_requests_pass` | **MET** | Passes |
| Origin edge cases refused (null, suffix, case, port, duplicate) | `test_origin_null_suffix_case_port_and_duplicate_origin_refused` | **MET** | Passes |
| Lifespan passes through; unknown scope types refused | `test_middleware_passes_lifespan_and_refuses_unknown_scope_types` | **MET** | Passes |
| Refusal never echoes Origin or Host | `test_refusal_never_echoes_origin_or_host` | **MET** | Passes |
| Cloud UI server wraps Streamlit with security middleware | `test_ui_server_wraps_streamlit_with_security_middleware` | **MET** | Passes |
| Cross-origin WebSocket on `/_stcore/stream` closed | `test_ui_server_closes_cross_origin_websocket_on_stcore_stream` | **MET** | Passes |
| Cloud compose publishes loopback only, one service, `--no-proxy-headers` | `test_cloud_compose_publishes_only_loopback_and_one_service`, `test_cloud_compose_runs_ui_server_without_proxy_headers` | **MET** | Passes |
| Cloud port differs from default compose; serve target matches | `test_cloud_compose_port_differs_from_every_default_compose_port`, `test_runbook_serve_target_matches_cloud_compose_port` | **MET** | Passes |
| Dedicated named network with single service | `test_cloud_compose_uses_dedicated_network_with_single_service` | **MET** | Passes |
| `streamlit run app.py` cannot serve private mode | `test_app_refuses_private_mode_when_not_served_by_ui_server` | **MET** | Passes |
| Runbook removes Funnel node attribute | `test_runbook_removes_funnel_node_attribute` | **MET** | Passes |
| Runbook serves HTTPS only and never enables Funnel | `test_runbook_serves_https_only_and_never_enables_funnel` | **MET** | Passes |
| Local shapes unchanged | `test_default_compose_and_dockerfile_cmd_unchanged` | **MET** | Passes |
| Certificate valid, headers through serve; no HTTP | VM | **PENDING HUMAN VM VERIFICATION** | V1, V2 (extended), V5 |

### P8-AC2: SSO login maps to P6 accounts

| Criterion | Test | Status | Note |
|---|---|---|---|
| Exactly one header value required | `test_identity_requires_exactly_one_header_value` | **MET** | Passes |
| Seam reads only `get_all` (not `[]`/`.get`) | `test_identity_seam_uses_get_all` | **MET** | Passes |
| Duplicate detection case-insensitive | `test_identity_duplicate_detection_is_case_insensitive` | **MET** | Passes (SPEC-GAP-141 fix applied) |
| Malformed values refused (Hypothesis) | `test_identity_rejects_malformed_values` | **MET** | Passes |
| Allowed login maps to `SSO_ACCOUNT` via `start_session` | `test_allowed_login_maps_to_configured_account_via_start_session` | **MET** | Passes (SPEC-GAP-140 fix applied) |
| Login comparison case-insensitive and constant-time | `test_allowed_login_comparison_is_lowercase_and_constant_time` | **MET** | Passes |
| Non-allow-list login refused | `test_login_not_on_allow_list_is_refused` | **MET** | Passes |
| Sign-in never creates an account | `test_sso_never_creates_an_account` | **MET** | Passes |
| Disabled or missing account refused | `test_sso_refused_for_disabled_or_missing_account` | **MET** | Passes |
| SSO session is ordinary hashed P6 session | `test_sso_session_is_ordinary_hashed_p6_session` | **MET** | Passes |
| Header ignored with `SSO_MODE=off` | `test_identity_header_ignored_when_sso_off` | **MET** | Passes |
| API never reads identity header | `test_api_never_reads_identity_header` | **MET** | Passes |
| Logs never contain identity value | `test_sso_logs_reason_enum_and_never_the_identity` | **MET** | Passes |
| Diagnostic route works/absent as configured | `test_identity_route_reports_without_session_or_value`, `test_identity_route_absent_when_sso_off_or_diagnostics_off` | **MET** | Passes |
| Diagnostic route hides account state from non-allowed identity | `test_identity_route_hides_account_state_from_non_allowed_identity` | **MET** | Passes |
| VM node tagged in runbook | `test_runbook_tags_the_vm_node` | **MET** | Passes |
| UI signs in with trusted identity | `test_ui_signs_in_with_trusted_identity` | **MET** | Passes |
| UI refusal page: no anonymous fallback, no password form | `test_ui_refused_identity_shows_fixed_page_without_fallback` | **MET** | Passes |
| Password form hidden; anonymous choice behind gate | `test_ui_sso_mode_hides_password_form_keeps_anonymous_choice` | **MET** | Passes |
| Sign-out does not re-sign-in; expiry clears state | `test_ui_sign_out_in_sso_mode_does_not_resign_in`, `test_ui_sso_session_expiry_clears_state` | **MET** | Passes |
| UI with SSO off identical to P6 | `tests/test_ui_accounts.py`, `tests/test_anonymous_mode.py` | **MET** | Passes (unchanged, 562 total pass) |
| Forged header through serve is replaced; VM-originated requests carry no identity | VM | **PENDING HUMAN VM VERIFICATION** | V3, V3b, V3c, V4, V9 |

### P8-AC3 (amended): provider policy by deployment mode

| Criterion | Test | Status | Note |
|---|---|---|---|
| `local` keeps `claude_code` default and all P6/P7 settings | `test_local_mode_is_default_and_keeps_claude_code` | **MET** | Passes |
| Unknown `DEPLOYMENT_MODE` rejected with fixed message | `test_unknown_deployment_mode_is_refused` | **MET** | Passes |
| `private_cloud` requires SSO, accounts, local backends | `test_private_mode_requires_sso_accounts_and_local_backends` | **MET** | Passes |
| `SSO_MODE=tailscale` refused outside `private_cloud` | `test_sso_tailscale_refused_outside_private_mode` | **MET** | Passes |
| Zero or two accounts refused at runtime | `test_private_mode_refuses_zero_or_two_accounts` | **MET** | Passes |
| Wrong or disabled single account refused | `test_private_mode_refuses_wrong_or_disabled_single_account` | **MET** | Passes |
| Refusal text fixed; no values, names or paths | `test_refusal_messages_are_fixed_and_leak_nothing` | **MET** | Passes |
| UI server lifespan refuses; API refuses in `private_cloud` | `test_ui_server_lifespan_runs_private_mode_check`, `test_api_refuses_to_start_in_private_mode` | **MET** | Passes |
| Admin CLI refuses a second account in `private_cloud` | `test_admin_cli_refuses_second_account_in_private_mode` | **MET** | Passes |
| Private mode refuses token/keys in environment | `test_private_mode_refuses_token_in_environment` | **MET** | Passes |
| Private mode refuses `TRUSTRAG_API_URL` and `API_KEY` | `test_private_mode_refuses_api_url` | **MET** | Passes |
| Settings errors never echo SSO values | `test_settings_errors_never_echo_sso_values` | **MET** | Passes |
| Cloud compose sets private-mode settings explicitly | `test_cloud_compose_sets_private_mode_explicitly` | **MET** | Passes |
| Second account refused on the VM | VM | **PENDING HUMAN VM VERIFICATION** | V7 |

### P8-AC4: secrets never in image or repo

| Criterion | Test | Status | Note |
|---|---|---|---|
| Token mounted read-only; no secret in `environment:`/`env_file` values | `test_cloud_compose_mounts_token_read_only_and_sets_no_secret_env` | **MET** | Passes |
| `.env.cloud.example` has placeholders only | `test_cloud_env_example_contains_no_secret_values` | **MET** | Passes |
| `.dockerignore`/`.gitignore` exclude `.env`, `secrets/`, `*.secret` | `test_secret_files_stay_git_and_docker_ignored` | **MET** | Passes |
| Cloud compose reads `.env.cloud` (not `.env`); `.env.cloud` is ignored | `test_cloud_compose_env_file_is_not_dot_env_and_is_ignored` | **MET** | Passes |
| Token path default is outside `$HOME` and repo | `test_cloud_compose_token_path_default_is_outside_home_and_repo` | **MET** | Passes |
| Runbook never expands secret into command line | `test_runbook_never_expands_secret_into_argv` | **MET** | Passes |
| Pins extended to cloud compose file | `test_docker_and_ci_use_pins[local]` | **MET** | Passes (server variant skips without DB URL — not related to P8 assertion) |
| File permissions and inspect check on VM | VM | **PENDING HUMAN VM VERIFICATION** | V6 |

### P8-AC5: reproducible from repo plus documented manual steps; nothing done by Claude

| Criterion | Test | Status | Note |
|---|---|---|---|
| Runbook covers all sections of 2.7 and all V-steps (incl. V3b, V3c, fail rule) | `test_runbook_covers_required_sections` | **MET** | Passes |
| No pipe-to-shell installers; code checked out by commit SHA | `test_runbook_has_no_pipe_to_shell_and_checks_out_a_commit_sha` | **MET** | Passes |
| Runbook references only repo files and cloud compose | `test_runbook_references_existing_repo_files` | **MET** | Passes |
| `docker compose -f docker-compose.cloud.yml config -q` succeeds | Verifier (this run) | **PASS** | `config -q --no-env-resolution` exit 0 |
| `docker compose -f docker-compose.cloud.yml build` | Deferred — Docker daemon unavailable | **PENDING HUMAN VM** | VM step 8 |
| Human performs every step; outputs recorded | VM | **PENDING HUMAN VM VERIFICATION** | V1–V8 |

---

## 3. Definition of Done checklist

- [x] Every AC in `docs/SPEC.md` for P8 has a test that passes. (68/68 P8 tests pass; VM checks are gate B.)
- [ ] Full quality gate green, run by verifier, output recorded. **Coverage 84.74% fails the 85% gate locally** (SPEC-GAP-092: the gate with server services is CI — 95.34% in P7; local run without DB/Redis is documented to fail). Docker build deferred.
- [ ] Coverage >= 85% overall; not lower than before P8. **84.74% locally** (see above; CI run with services is the gated run per SPEC-GAP-092).
- [x] No open critical/high review findings; mediums fixed or accepted. All H1–H3 and M1–M6 findings addressed.
- [x] New security-relevant behaviour added to `THREAT_MODEL.md` with regression tests (rows 64–82; each cites a passing test).
- [x] Significant decisions in ADRs 0016, 0017, 0018 (Accepted); `ARCHITECTURE.md`, `README.md`, `CHANGELOG.md` updated in the diff.
- [x] `make eval-free` shows no regression vs `eval/results/RESULTS.md` (see section 4).
- [x] No secrets, no `.env` contents, no invisible characters, no debug leftovers (confirmed: G5 pass, no `.env` / `.env.cloud` in git status, no pdb/breakpoint/print in new modules).

---

## 4. Offline eval comparison

Command run: `.venv/bin/python -m eval.run_eval --suite free`

| Metric | Baseline (`RESULTS.md`) | This run | Match |
|---|---|---|---|
| Retrieval questions | 56 | 56 | Yes |
| Recall@4 | 100% | 100% | Yes |
| MRR | 0.97 | 0.97 | Yes |
| Injection benchmark attacks | 30 | 30 | Yes |
| Precision (rules only) | 91% | 91% | Yes |
| Recall (rules only) | 67% | 67% | Yes |
| False-alarm rate | 7% | 7% | Yes |
| Qasper answerable questions | 138 | 138 | Yes |
| Qasper Recall@4 | 53% | 53% | Yes |
| Qasper MRR | 0.36 | 0.36 | Yes |
| Claude calls made | 0 | 0 | Yes |

P8 changed no retrieval code, prompts, or eval suite. No regression.

---

## 5. P8 SPEC-GAPs and their status

| ID | Description | Status at gate A |
|---|---|---|
| 093 | Identity header name; whether serve strips forged copies | Open — confirm at V3 / V3b / V3c |
| 094 | `tailscale serve` syntax | Open — human confirms with `--help` and records in report |
| 095 | No HTTP listener (deviation from "HTTP redirects") | Resolved — accepted by human 2026-11-06 |
| 096 | Security headers and layer | Resolved — accepted by human 2026-11-06 |
| 097 | `st.App` under uvicorn parity | Resolved — T3a confirmed; `SPEC-GAP-138` closed |
| 098 | Cross-origin requests | Resolved — accepted by human 2026-11-06 |
| 099 | What is exposed | Resolved — accepted by human 2026-11-06 |
| 100 | Identity → account mapping | Resolved — accepted by human 2026-11-06 |
| 101 | UI in SSO mode | Resolved — accepted by human 2026-11-06 |
| 102 | Private mode declaration | Resolved — accepted by human 2026-11-06 |
| 103 | "Exactly one account" | Resolved — accepted by human 2026-11-06 |
| 104 | Root-managed files instead of OCI Vault (deviation) | Resolved — accepted by human 2026-11-06 |
| 105 | Oracle free-tier limits | Resolved — accepted by human 2026-11-06 (risk documented) |
| 106 | Container resource limits | Open — confirm at V8 (memory measurement) |
| 107 | Backups | Resolved — accepted by human 2026-11-06 |
| 108 | VM image and package sources | Resolved — accepted by human 2026-11-06 |
| 109 | SSH and OCI ingress | Resolved — accepted by human 2026-11-06 |
| 110 | Tailnet hardening | Open — confirm at V-checks (key expiry, policy) |
| 111 | Image delivery | Resolved — accepted by human 2026-11-06 |
| 112 | Two-stage gate | Resolved — accepted by human 2026-11-06 |
| 113 | Logging the identity | Resolved — accepted by human 2026-11-06 |
| 114 | Deferred P6/P7 items | Resolved — accepted by human 2026-11-06 |
| 115 | Diagnostic route | Resolved — accepted by human 2026-11-06 |
| 116 | Tagged-node identity omission by serve | Resolved — accepted by human 2026-11-06; confirm V9 |
| 117 | V3c device | Open — confirm at V3c |
| 118 | Settings file name and ignore patterns | Resolved — accepted by human 2026-11-06 |
| 119 | Host port 7861 | Resolved — accepted by human 2026-11-06 |
| 120 | In-process marker | Resolved — T3a confirmed `app.py` same process |
| 121 | Unix-socket target for serve | Resolved — TCP loopback; accepted residual |
| 122 | Env vars refused in private mode | Resolved — accepted by human 2026-11-06 |
| 123 | Funnel node attribute syntax | Open — confirm at V5 |
| 124 | Diagnostic route permanence | Resolved — accepted by human 2026-11-06 |
| 125 | Container `appuser` uid vs host `ubuntu` uid | Open — confirm at V6 |
| 126 | Claude Code npm package without integrity hash | Resolved — recorded only; no P8 change |
| 127 | Docker Engine loopback-publish fix | Open — confirm at V8 |
| 128 | CLI concurrent create race | Resolved — accepted by human 2026-11-06 |
| 138 | T3a: `enableCORS=false` set programmatically | Resolved 2026-11-17 — implemented in `src/ui_server.py` line 32 |
| 139 | `SSO_ALLOWED_LOGIN` regex stricter than plan | Open — confirm with human |
| 140 | `FakeAuthenticator.add_user` missing SQLite record | Resolved — fix applied (tests now use `p6_support.add_account`; all 3 tests pass) |
| 141 | `_GetAllOnlyHeaders.get_all` aggregation bug | Resolved — fix applied (`get_all` now aggregates all case-matching keys; test passes) |
| 142 | `test_server_env_file_is_git_and_docker_ignored[local]` literal vs glob | Resolved — `_covers_env_server()` helper now accepts globs via `fnmatch`; `[local]` passes |

Note on SPEC-GAPs 140, 141, 142: the SPEC-GAPS.md entries still read "open — QA design bug, reported to manager" but the bugs were fixed during T7 and all affected tests now pass. The SPEC-GAPs.md status rows were not updated to "resolved". This is an open documentation inconsistency.

---

## 6. Open findings

### Finding F1: Coverage 84.74% — below 85% gate (locally)

**Severity:** Gate flag (not a code bug)
**Root cause:** Server-backend tests (203 of 267 skips) require `TRUSTRAG_TEST_DATABASE_URL` and `TRUSTRAG_TEST_REDIS_URL`. Without them `src/pgvector_store.py` measures 34% and `src/state_postgres.py` measures 41%, dragging the total below 85%.
**Reference:** SPEC-GAP-092 (resolved 2026-11-06): the gated run is the CI run with server services. The local run is documented to fail.
**Action:** No code change needed. CI provides the services; the CI run is the gate.

### Finding F2: Docker daemon unavailable — build not run locally

**Severity:** Limitation (environment, not code)
**Root cause:** Colima Docker VM is not running on the development machine. `docker compose build` and `docker compose -f docker-compose.cloud.yml build` could not be executed.
**Action:** Deferred to the human's VM step. The plan (section 5, T8) explicitly allows measuring memory on the arm64 dev machine if the daemon is available; it is not, so this step is fully deferred to the human's VM.

### Finding F3: SPEC-GAPs 140, 141, 142 not marked resolved in SPEC-GAPS.md

**Severity:** Documentation inconsistency
**Root cause:** The T7 fix round applied fixes for all three QA bugs but did not update the SPEC-GAPs.md entries from "open" to "resolved".
**Action:** The human should update rows 140, 141, 142 to "resolved — fix applied 2026-11-17" when committing the phase.

### Finding F4: SPEC-GAP-139 open — `SSO_ALLOWED_LOGIN` regex stricter than plan

**Severity:** Open question for human
**Detail:** The plan says "ASCII printable, no comma or whitespace, 3–254 chars". The implementation uses an email-safe character set `[a-zA-Z0-9!#$%&'*+./=?@^_`{|}~\-]{3,254}` which excludes `<`, `>`, and other printable ASCII characters. This is stricter, which is safer, but it deviates from the plan. If the human's Tailscale login contains any excluded character, sign-in will be refused.
**Action:** Human should confirm whether the email-safe character set covers their Tailscale login.

---

## 7. Two-stage gate note

**Gate A (this report):** Automated checks only. Covers all 68 P8 automated tests (562 total passed, 0 failed). Coverage 84.74% locally (expected; CI gate is 85%+ with server services per SPEC-GAP-092). Docker build deferred.

**Gate B (human, on the VM):** V1–V9 (including V3b, V3c). These checks can only be performed on the Oracle Always Free VM with Tailscale configured. Per the plan (section 3.6) and SPEC-GAP-112: the verifier marks them "human-verified" after the human records outputs in this report, and `p8-verified` is tagged only after gate B passes.

**Fail rule (review H2):** Any 200 response or `auth.sso_login_succeeded` log event in V3, V3b, V3c, or V9 is a failure. `SSO_MODE` must stay `off` and P8-AC2 is blocked until the human decides.

### V1–V9 placeholder (gate B — to be filled by the human)

| # | Check | Result | Output |
|---|---|---|---|
| V1 | `curl -sSI https://<PUBLIC_HOSTNAME>/` from tailnet device | PENDING | |
| V2 | `sudo ss -tlnp` on VM; curl probes from tailnet device | PENDING | |
| V3 | Forged header through serve (`SSO_DIAGNOSTICS=true`) | PENDING | |
| V3b | WebSocket handshake with forged header | PENDING | |
| V3c | Tagged/shared source device or policy evidence | PENDING | |
| V4 | Owner opens URL in browser — signs in as `SSO_ACCOUNT` | PENDING | |
| V5 | Non-tailnet probes; `tailscale funnel status`; policy excerpt | PENDING | |
| V6 | File permissions; `docker inspect`; `sudo -u ubuntu cat` fails | PENDING | |
| V7 | Second account refused with fixed message | PENDING | |
| V8 | `docker version`, `tailscale version`, `git rev-parse HEAD`, `nproc`, `free -g`, `docker stats` idle | PENDING | |
| V9 | `SSO_DIAGNOSTICS=true`: curl from VM host and from inside container both give 403 | PENDING | |

---

## Verdict

**NOT VERIFIED** (Gate A)

Reason: Coverage gate fails locally at 84.74% (gate = 85%). This is the expected and documented behaviour per SPEC-GAP-092: the CI run with server backend services is the gated run; the local run without `TRUSTRAG_TEST_DATABASE_URL` / `TRUSTRAG_TEST_REDIS_URL` is documented to fail. All 68 P8-specific tests pass. All other automated gates (ruff check, ruff format, mypy, invisible chars, eval-free) pass. Docker build deferred to the human's VM.

For the full VERIFIED verdict: (1) CI must show the server-backend run at >= 85%, and (2) gate B (V1–V9) must be completed by the human on the VM with all V-steps passing and no V3/V3b/V3c/V9 `auth.sso_login_succeeded` event.

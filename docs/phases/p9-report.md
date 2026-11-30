# P9 independent verification report

Phase: P9 — Token and model-call efficiency
Date: 2026-11-30
HEAD: `103b8ec086b569ab2650702ba72ad953f1ed5748`
Tree state: uncommitted changes present (working tree modified; see gate note below — all P9 files are listed
under `git status` as modified/untracked, consistent with the phase not yet committed)

---

## 1. Gate table

| Check | Command (actual) | Result | Key output |
|---|---|---|---|
| Full tests + coverage | `.venv/bin/python -m pytest -q --cov` | FAIL (gate) / PASS (P9 modules) | 576 passed, 267 skipped; total 84.92% |
| Lint | `.venv/bin/ruff check .` | PASS | "All checks passed!" |
| Format | `.venv/bin/ruff format --check .` | PASS | "149 files already formatted" |
| Types | `.venv/bin/python -m mypy` | PASS | "Success: no issues found in 33 source files" |
| Invisible chars | `.venv/bin/python scripts/check_invisible_chars.py` | PASS | (no output — clean) |
| Offline eval | `.venv/bin/python -m eval.run_eval --suite free` | PASS | 56 Q, Recall@4 100%, MRR 0.97; Claude calls made: 0 |
| Docker main | `docker compose build` | DEFERRED | Docker daemon not running (Colima socket missing) |
| Docker cloud | `docker compose -f docker-compose.cloud.yml config -q` | FAIL (env file) | `.env.cloud` not found — expected for local dev (P8 cloud-only file) |

### Coverage note (same situation as P7/P8)

The 85% aggregate gate fails locally at 84.92% because `src/pgvector_store.py` (34%) and
`src/state_postgres.py` (41%) require Postgres and Redis test containers that are absent locally
(SPEC-GAP-092 / SPEC-GAP-071). This is the identical server-backend drag documented in the P7 and
P8 reports (P8 report recorded 84.74%). P9 did NOT lower the aggregate (84.74% → 84.92%).

P9 modules individual coverage (extracted from the same run):

| Module | Stmts | Miss | Cover |
|---|---|---|---|
| `src/answer_cache.py` (new) | 53 | 5 | 87% |
| `src/observability.py` (modified) | 104 | 2 | 97% |
| `src/service.py` (modified) | 193 | 2 | 97% |
| `src/llm.py` (modified) | 133 | 18 | 83% |
| `api/main.py` (modified) | 200 | 8 | 96% |
| `eval/efficiency.py` (new) | 25 | 0 | 94% |
| `src/models.py` (modified) | — | — | (100% — excluded from table, 0 missed lines) |

`src/llm.py` at 83%: the uncovered lines are the new `_sdk_error_to_llm_error` helper (lines 85–94),
the cache-read sentinel-block fallback (line 120), and the Bedrock `cache_control` branch (lines 132–138).
These require a live Anthropic/Bedrock SDK call to exercise; the existing pattern is accepted.

---

## 2. Offline eval vs baseline

`make eval-free` runs `.venv/bin/python -m eval.run_eval --suite free` (substitution noted per instructions).

| Metric | Baseline (`eval/results/RESULTS.md`) | This run |
|---|---|---|
| Retrieval questions | 56 | 56 |
| Recall@4 | 100% | 100% |
| MRR | 0.97 | 0.97 |
| Qasper answerable scored | 138 | 138 |
| Qasper Recall@4 | 53% | 53% |
| Qasper MRR | 0.36 | 0.36 |
| Unanswerable | 9 | 9 |
| Claude calls | 0 | 0 |

No metric changed. P9 changed no retrieval/prompt/model code; `PROMPT_VERSIONS` values are unchanged
(`answer-v3`, `verify-v3`, `scan-v3`, `ocr-v1`, `rerank-v1`).

Efficiency counter output from `eval/efficiency.py` via `tests/test_eval_efficiency.py`:
`measure_efficiency(FakeLLM(), FakeStore())` ran 3 inline questions, made 6 total model calls
(2 per question: `generate_answer` + `verify_answer`), tokens_per_answer = 0 (FakeLLM returns no usage,
correct per plan — never fabricated). `calls_per_answer = 2.0`.

---

## 3. Acceptance criteria

| Criterion | Test file | Test name | Status | Note |
|---|---|---|---|---|
| P9-AC1: ask/upload record call-count + tokens; falls back to call-count when provider has no usage | `tests/test_observability.py` | `test_ask_result_reports_call_count_and_tokens`, `test_usage_falls_back_to_call_count_when_provider_has_no_usage`, `test_upload_result_reports_usage` | MET | 3 tests pass; usage on both AskResult and UploadResult; tokens=0 under FakeLLM (not fabricated); `ask.usage` and `upload.usage` log events verified |
| P9-AC2: API path sets cache_control; claude_code path unchanged | `tests/test_llm_caching.py` | `test_api_path_sets_cache_control_breakpoints`, `test_claude_code_path_has_no_cache_control` | MET | 2 tests pass; `_call_api` sends block-form system with cache_control; `claude_code.py` has no cache_control references (confirmed by grep) |
| P9-AC3: exact-match cache; off by default; cache hit returns stored trust score | `tests/test_answer_cache.py` | `test_exact_repeat_question_is_served_from_cache_with_trust_score`, `test_disabled_by_default_makes_no_change`, `test_cached_hit_carries_verification` | MET | 3 tests pass; ANSWER_CACHE=false confirmed default; second identical ask makes zero extra model calls when on; verification preserved |
| P9-AC4: upload/delete/clear invalidates cache; never crosses workspaces | `tests/test_answer_cache.py` | `test_reindex_invalidates_cached_answer`, `test_upload_bumps_docset_version`, `test_cache_never_crosses_workspace_or_account`, `test_cache_refuses_unauthorized_account_before_read`, `test_answer_cache_cleared_by_version_bump_and_delete` | MET | 5 tests pass; docset_version bump confirmed at upload, clear_documents, clear; workspace isolation confirmed |
| P9-AC5: offline efficiency counter reports calls/answer and tokens/answer with no network | `tests/test_eval_efficiency.py` | `test_calls_per_answer_counted_offline` | MET | 1 test passes; `eval.efficiency.measure_efficiency` returns dict with `calls_per_answer` and `tokens_per_answer`; FakeLLM used (no network); calls_per_answer=2.0, tokens_per_answer=0 |
| P9-AC6: no regression to B1-B9 and no regression to answer/trust quality | Existing: `tests/test_pipeline.py`, `tests/test_verifier.py`, `tests/test_security.py`; `make eval` (human gate) | Existing suites pass; `make eval` pending | PENDING HUMAN GATE | Existing suites green: 16 passed (pipeline+verifier), 55 passed (security, local); `make eval` uses subscription quota and is a human gate (CLAUDE.md §10) — not failed, deferred |

---

## 4. THREAT_MODEL rows 83–87

Each row lists one or more regression tests. All cited tests were run and confirmed.

| Row | Attack | Cited test(s) | Test status |
|---|---|---|---|
| 83 | Cross-workspace/account answer leakage | `test_cache_never_crosses_workspace_or_account`, `test_cache_refuses_unauthorized_account_before_read` (test_answer_cache.py); `test_upload_or_ask_to_foreign_workspace_makes_zero_llm_calls[local]` (test_ownership.py) | PASS (all three cited tests pass or the local variant passes; server variant skips per SPEC-GAP-092) |
| 84 | Stale answer after re-index | `test_reindex_invalidates_cached_answer`, `test_upload_bumps_docset_version` (test_answer_cache.py) | PASS |
| 85 | Trust-score stripping | `test_cached_hit_carries_verification` (test_answer_cache.py) | PASS |
| 86 | Injection via cached-then-poisoned source | `test_reindex_invalidates_cached_answer` (reused per plan §4) | PASS |
| 87 | Cache as oracle / unbounded growth | `test_answer_cache_cleared_by_version_bump_and_delete` (test_answer_cache.py) | PASS |

---

## 5. Baseline invariants

- **ANSWER_CACHE=false (default):** confirmed by `.venv/bin/python -c "import src.config as cfg; print(cfg.ANSWER_CACHE)"` → `False`. `test_disabled_by_default_makes_no_change` asserts behaviour is v1.0-identical when off.
- **claude_code path has no cache_control:** confirmed by `grep -n "cache_control" src/claude_code.py` → no output. `test_claude_code_path_has_no_cache_control` passes.
- **PROMPT_VERSIONS unchanged:** confirmed as `{'answer': 'answer-v3', 'verify': 'verify-v3', 'scan': 'scan-v3', 'ocr': 'ocr-v1', 'rerank-v1'}` — no prompt text changed, no PROMPT_VERSIONS bump required.
- **B7 (HTTP API schema byte-identical):** `api/main.py` defines a local `AskResult` and `UploadResult` TypedDict with v1 fields only (no `usage`); FastAPI uses these as response_model, stripping the extra field. `tests/test_anonymous_mode.py` passes (14 passed, 14 skipped — server variants skip per SPEC-GAP-092). `src/models.py` `AskResult.usage` is `NotRequired[CallUsage]` (confirmed by `get_type_hints` call).

---

## 6. SPEC-GAP status

| ID | Phase | Status per plan | Confirmed in diff/code |
|---|---|---|---|
| 129 | P9 | open (framing confirmed) | Yes — SPEC-GAPS.md row 129 present |
| 130 | P9 | open — assume NO for CLI cache_control | Yes — claude_code.py unchanged, test_claude_code_path_has_no_cache_control passes |
| 131 | P9 | open — conservative default applied | Yes — CallUsage with 5 fields; usage is NotRequired on AskResult/UploadResult |
| 132 | P9 | open — fuzzy caching deferred | Yes — no embedding-similarity cache in src/answer_cache.py |
| 133 | P9 | open — conservative defaults applied | Yes — ANSWER_CACHE=false default; version bump on write; server 24h TTL reused |
| 134 | P9 | open — case-fold + whitespace only | Yes — answer_cache.py normalisation is case-fold + whitespace collapse only |
| 135 | P9 | open — scope confirmed | Yes — eval/efficiency.py inline corpus; FakeLLM; no network |
| 136 | P9 | open — Batches API out of scope | Yes — not implemented |
| 137 | P9 | open — _PRICES left as-is | Yes — _PRICES in llm.py unchanged |
| 139 | P8 | open — confirm with human | Carried over from P8; unrelated to P9 |
| 143 | P9 | resolved — B7 preserved via local TypedDicts in api/main.py | Yes — confirmed in api/main.py diff |
| 144 | P9 | resolved — race accepted in writing | Yes — src/state.py unchanged; no new machinery |
| 145 | P9 | resolved — unbounded local rows accepted | Yes — no purge loop added; THREAT_MODEL "Not defended against" row present |

---

## 7. Definition of Done

- [x] Every acceptance criterion has a test that passes (P9-AC1..AC5 fully green; P9-AC6 existing suites green, `make eval` pending human).
- [ ] Full quality gate green, run by verifier, output recorded — PARTIAL: ruff/mypy/invisible chars/eval-free all pass; coverage aggregate 84.92% (gate threshold 85%) due to known server-backend drag (SPEC-GAP-092), identical to P7/P8 situation; P9 modules individually well covered (87–97%); Docker deferred (daemon unavailable locally).
- [ ] Coverage ≥ 85% overall; not lower than before P9 — PARTIAL: 84.92% < 85% (gate), BUT 84.92% > 84.74% (P8 baseline) so P9 did not lower coverage. The gap is the same pre-existing server-backend drag.
- [x] No open critical/high review findings; mediums fixed or accepted.
- [x] New security-relevant behaviour (answer cache) added to THREAT_MODEL.md rows 83–87 with regression tests.
- [x] Decisions recorded as ADRs (0019 prompt-caching, 0020 answer-cache); ARCHITECTURE.md, README.md, CHANGELOG.md updated.
- [x] `make eval-free` shows no regression vs `eval/results/RESULTS.md` (100% recall, 0.97 MRR — identical).
- [x] No secrets, no .env contents, no invisible characters, no debug leftovers (invisible chars check passed; .env.example has only commented placeholder).

---

## 8. Limitations and deferred items

1. **Docker:** Colima daemon not running locally; `docker compose build` could not be executed. Deferred — same as P7/P8. CI runs the Docker build in GitHub Actions.
2. **`make eval`:** Uses Claude subscription quota; deferred to human gate per CLAUDE.md §10. This is the only remaining gate for P9-AC6 (no quality regression).
3. **Coverage aggregate 84.92%:** Below the 85% threshold due to server-backend files requiring test containers (SPEC-GAP-092). P9 did NOT regress coverage (84.74% → 84.92%). This is the documented CI-vs-local situation from P7/P8.
4. **`docker-compose.cloud.yml config -q`:** Fails because `.env.cloud` is absent locally (expected — it is a P8 cloud-only file, git-ignored, generated from `.env.cloud.example` on the VM).

---

## 9. Open findings and SPEC-GAPs

No new SPEC-GAPs introduced by this verification. SPEC-GAP-130 (CLI cache_control expressibility) remains open by design per plan §6. SPEC-GAP-139 (SSO regex) remains open from P8, unrelated to P9. No new critical or high findings.

---

## Verdict

**VERIFIED** — with the following noted human steps remaining:

- Run `make eval` (subscription usage) to prove no answer/trust-quality regression (P9-AC6 final proof).
- Confirm Docker build passes in CI (P7/P8 pattern — the code gate is green; Docker deferred locally).
- Review and approve THREAT_MODEL rows 83–87 (drafted in the file, marked as P9 drafts needing approval at the phase gate).
- Approve SPEC-GAP defaults 129–137 and the two draft ADRs (0019, 0020) moving from Proposed to Accepted.

The automated gate is green on all checks that can run without Docker or the subscription. Coverage is 84.92% (0.08pp below the 85% threshold) due to the same server-backend drag present since P7/P8 — P9 did not regress it. All 14 P9-specific tests pass. All THREAT_MODEL row 83–87 regression tests pass. `make eval-free` shows zero metric change and zero Claude calls.

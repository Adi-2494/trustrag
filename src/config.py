"""
Central configuration.

Two kinds of values live here:
- deployment settings (provider, limits, paths, policy) come from the environment via `settings.Settings`,
  which validates them at import time, so a bad .env fails fast with a clear message;
- product tuning (chunk size, prompts' token limits, thresholds) are constants, chosen and justified by the
  evaluation suite (eval/results/RESULTS.md).
No secrets are stored here.
"""

import os
from typing import TypedDict

from dotenv import load_dotenv

from src.settings import load_settings

load_dotenv()  # API keys / tokens are read from the environment by llm.py and claude_code.py
SETTINGS = load_settings()

# ---------------------------------------------------------------------------
# Claude access
# ---------------------------------------------------------------------------
PROVIDER = SETTINGS.llm_provider
AWS_REGION = SETTINGS.aws_region


# "answer" writes the reply; "checker" does the cheap, high-volume jobs (fact-checking, scanning, OCR).
# effort None means "don't send the parameter" (Haiku 4.5 rejects it).
class ModelChoice(TypedDict):
    answer: str
    answer_effort: str | None
    checker: str
    checker_effort: str | None


MODELS: dict[str, ModelChoice] = {
    "claude_code": {
        "answer": "claude-sonnet-5-5",
        "answer_effort": "low",
        "checker": "claude-haiku-5-5",
        "checker_effort": "low",
    },
    "anthropic": {
        "answer": "claude-sonnet-5-5",
        "answer_effort": "low",
        "checker": "claude-haiku-5-5",
        "checker_effort": "low",
    },
    "bedrock": {
        "answer": "anthropic.claude-opus-5-5",
        "answer_effort": "low",
        "checker": "anthropic.claude-haiku-4-5",
        "checker_effort": None,
    },
}
ANSWER_MODEL = MODELS[PROVIDER]["answer"]
ANSWER_EFFORT = MODELS[PROVIDER]["answer_effort"]
CHECKER_MODEL = MODELS[PROVIDER]["checker"]
CHECKER_EFFORT = MODELS[PROVIDER]["checker_effort"]

# Thinking tokens count toward these limits, so they are generous enough to avoid truncated answers.
ANSWER_MAX_TOKENS = 4000
VERIFY_MAX_TOKENS = 3000
SCAN_MAX_TOKENS = 2000
MAX_RETRIES = 3
CLAUDE_CODE_TIMEOUT = 120  # seconds per subscription-mode call

# ---------------------------------------------------------------------------
# Chunking and retrieval (values chosen by the evaluation ablation)
# ---------------------------------------------------------------------------
CHUNK_SIZE = 800
CHUNK_OVERLAP = 150
CHUNK_STRATEGY = "fixed"  # "fixed" or "section" (heading-aware)
TOP_K = 4
RETRIEVAL_MODE = SETTINGS.retrieval_mode  # "semantic" or "hybrid" (semantic + BM25 keyword search)
CANDIDATES_FOR_RERANK = 12  # how many candidates hybrid search / the reranker choose from
RERANK = SETTINGS.rerank

# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
CHROMA_DIR = SETTINGS.chroma_dir
STATE_DB = os.path.join(CHROMA_DIR, "trustrag_state.sqlite")  # caches and rate limits, shared across processes

# ---------------------------------------------------------------------------
# OCR for scanned PDFs
# ---------------------------------------------------------------------------
OCR_MIN_CHARS = 50  # a page with less extractable text than this is treated as scanned
OCR_MAX_PAGES = 50  # cost cap per file
OCR_MAX_TOKENS = 3000
OCR_WORKERS = 4

# ---------------------------------------------------------------------------
# Answers and trust score
# ---------------------------------------------------------------------------
REFUSAL_TEXT = "The documents do not contain this information."
TRUST_GREEN = 80
TRUST_ORANGE = 50

# ---------------------------------------------------------------------------
# Security and abuse limits
# ---------------------------------------------------------------------------
APP_PASSWORD = SETTINGS.app_password
API_KEY = SETTINGS.api_key
MAX_LOGIN_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 60
MAX_CALLS_PER_HOUR = SETTINGS.max_calls_per_hour  # all users together - protects the plan / bill
MAX_QUESTIONS_PER_HOUR = SETTINGS.max_questions_per_hour
MAX_FILES_PER_SESSION = SETTINGS.max_files_per_session
MAX_UPLOAD_MB = 25  # keep in sync with .streamlit/config.toml
MAX_PDF_PAGES = 300
OCR_MAX_RENDER_PX = 1568
WORKSPACE_MAX_AGE_HOURS = 24
CLAUDE_TOKEN_FILE = SETTINGS.claude_token_file  # mounted secret keeps the token out of `docker inspect`
LOG_LEVEL = SETTINGS.log_level

# Accounts (P6, ADR 0011 / 0012). Settings-backed values are operator-tunable; the rest are fixed by the ADR.
ACCOUNTS_ENABLED = SETTINGS.accounts_enabled
SESSION_IDLE_MINUTES = SETTINGS.session_idle_minutes
SESSION_MAX_HOURS = SETTINGS.session_max_hours
LOGIN_MAX_FAILURES_PER_USER = SETTINGS.login_max_failures_per_user
LOGIN_MAX_FAILURES_PER_CLIENT = SETTINGS.login_max_failures_per_client
LOGIN_WINDOW_MINUTES = SETTINGS.login_window_minutes
LOGIN_MAX_PER_SECOND = SETTINGS.login_max_per_second  # all clients together
MAX_WORKSPACES_PER_ACCOUNT = SETTINGS.max_workspaces_per_account
MAX_SESSIONS_PER_ACCOUNT = SETTINGS.max_sessions_per_account
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 2**28  # 256 MiB: scrypt needs 128 * N * R = 128 MiB at the parameters above
KDF_MAX_CONCURRENT = 2  # simultaneous password hashes; more logins get a quick "try again later"
KDF_WAIT_SECONDS = 5
LOGIN_BODY_MAX_BYTES = 4096
PASSWORD_MIN_CHARS = 12
PASSWORD_MAX_CHARS = 1024

# Storage backends (P7, ADR 0013-0015). Local mode is chroma + sqlite; server mode is pgvector + redis.
# Modules read these as `config.X` at call time. The URLs carry credentials: never log or echo them.
VECTOR_STORE = SETTINGS.vector_store
STATE_BACKEND = SETTINGS.state_backend
DATABASE_URL = SETTINGS.database_url
REDIS_URL = SETTINGS.redis_url
PG_SCHEMA = "trustrag"
REDIS_PREFIX = "trustrag:{t}:"  # {t} is a hash tag: all keys of one tenant map to one cluster slot
EMBEDDING_DIM = 384  # all-MiniLM-L6-v2
STATE_CLOCK = "store"  # "caller" only in tests; deliberately not an environment setting
SERVER_CACHE_TTL_HOURS = 24
PG_LOCK_TIMEOUT_MS = 5000
PG_STATEMENT_TIMEOUT_MS = 15000
PG_IDLE_IN_TRANSACTION_TIMEOUT_MS = 30000
PG_MAX_CONNECTIONS_PER_PROCESS = 10
PG_POOL_WAIT_SECONDS = 5
REDIS_TIMEOUT_SECONDS = 5
STORAGE_UNAVAILABLE_MESSAGE = "Storage is temporarily unavailable. Please try again."  # fixed: never driver text

# ---------------------------------------------------------------------------
# Injection scanner
# ---------------------------------------------------------------------------
SCAN_BATCH_SIZE = 10
SCAN_WORKERS = 4
SEAM_CHARS = 300  # characters each side of a chunk join checked for split attacks
DEFAULT_EXCLUDED_RISKS = SETTINGS.scan_excluded_risks  # always removed; users can only add stricter levels

# Prompt versions are logged with every call and stored with evaluation results, so a change in behaviour
# can be traced to the prompt change that caused it.
PROMPT_VERSIONS = {
    "answer": "answer-v3",
    "verify": "verify-v3",
    "scan": "scan-v3",
    "ocr": "ocr-v1",
    "rerank": "rerank-v1",
}

# ---------------------------------------------------------------------------
# Efficiency (P9)
# ---------------------------------------------------------------------------
ANSWER_CACHE: bool = SETTINGS.answer_cache  # off by default (SPEC-GAP-133)

# ---------------------------------------------------------------------------
# Cloud deployment (P8, ADR 0016/0017/0018)
# ---------------------------------------------------------------------------
# Mirrors of the pydantic-settings values, read at call time like the P6 settings above.
DEPLOYMENT_MODE = SETTINGS.deployment_mode  # "local" or "private_cloud"
SSO_MODE = SETTINGS.sso_mode  # "off" or "tailscale"
SSO_ALLOWED_LOGIN = SETTINGS.sso_allowed_login
SSO_ACCOUNT = SETTINGS.sso_account
PUBLIC_HOSTNAME = SETTINGS.public_hostname
SSO_DIAGNOSTICS = SETTINGS.sso_diagnostics

# The header name `tailscale serve` injects (ADR 0017, SPEC-GAP-093).
SSO_IDENTITY_HEADER = "Tailscale-User-Login"
SSO_IDENTITY_MAX_CHARS = 254

# Security headers added by SecurityMiddleware to every HTTP response (P8-AC1, SPEC-GAP-096).
# HSTS: 1 year, no includeSubDomains, no preload (conservative: applies only to this ts.net name).
# No full CSP: Streamlit's inline scripts make a strict CSP impractical without a nonce infrastructure.
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Strict-Transport-Security", "max-age=31536000"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Permissions-Policy", "geolocation=(), microphone=(), camera=()"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Content-Security-Policy", "frame-ancestors 'none'"),
)

# Fixed refusal sentence for ADR 0016 (private mode without the middleware marker).
# Never mentions variable names, paths or values.
PRIVATE_MODE_REFUSAL = "This application must be served by the cloud UI server in private_cloud mode."

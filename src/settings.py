"""
Deployment settings read from the environment / .env and validated at startup.

Anything an operator may change per deployment lives here; a bad value (unknown provider, negative limit,
unknown risk level) fails fast with a clear error instead of misbehaving later.
"""

import re
from typing import Annotated, Any, Literal

from pydantic import Field, ModelWrapValidatorHandler, ValidationError, field_validator, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Provider = Literal["claude_code", "anthropic", "bedrock"]
DeploymentMode = Literal["local", "private_cloud"]
SsoMode = Literal["off", "tailscale"]
_RISKS = ("HIGH", "MEDIUM", "LOW")
_PG_SCHEMES = ("postgresql://", "postgres://")
_REDIS_SCHEMES = ("redis://", "rediss://")
# SSO_ALLOWED_LOGIN: characters valid for an email-like identity, no comma, whitespace, control or
# HTML-injection characters (<, >). The plan says "ASCII printable, no comma/whitespace" which is
# broader; we apply the stricter email-safe character set as the conservative default (SPEC-GAP-139).
# Allowed: a-z, A-Z, 0-9, and email-safe specials: ! # $ % & ' * + . / = ? @ ^ _ ` { | } ~ -
_SSO_LOGIN_RE = re.compile(r"[a-zA-Z0-9!#$%&'*+./=?@^_`{|}~\-]{3,254}")
# PUBLIC_HOSTNAME: lowercase DNS label sequence ending in .ts.net, no scheme/port/path
_HOSTNAME_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.ts\.net")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    llm_provider: Provider = "claude_code"
    aws_region: str = "us-east-1"
    chroma_dir: str = "chroma_db"

    app_password: str = ""
    api_key: str = Field(default="", description="If set, the HTTP API requires it in the X-API-Key header.")
    max_calls_per_hour: int = Field(default=200, gt=0)
    max_questions_per_hour: int = Field(default=30, gt=0)
    max_files_per_session: int = Field(default=20, gt=0)
    scan_excluded_risks: Annotated[list[str], NoDecode] = ["HIGH"]
    claude_token_file: str = "/run/secrets/claude_code_oauth_token"  # noqa: S105 - a file path, not a secret
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    retrieval_mode: Literal["semantic", "hybrid"] = "hybrid"
    rerank: bool = False

    # Accounts (P6, ADR 0011/0012): opt-in; every number is > 0 and bounded so a typo cannot disable a limit.
    accounts_enabled: bool = False
    session_idle_minutes: int = Field(default=120, gt=0, le=1440)
    session_max_hours: int = Field(default=24, gt=0, le=720)
    login_max_failures_per_user: int = Field(default=5, gt=0, le=100)
    login_max_failures_per_client: int = Field(default=20, gt=0, le=1000)
    login_window_minutes: int = Field(default=15, gt=0, le=1440)
    login_max_per_second: int = Field(default=5, gt=0, le=100)
    max_workspaces_per_account: int = Field(default=10, gt=0, le=1000)
    max_sessions_per_account: int = Field(default=10, gt=0, le=100)

    # Server mode (P7, ADR 0013-0015): opt-in. URLs carry credentials, so they are never echoed in an error.
    vector_store: Literal["chroma", "pgvector"] = "chroma"
    state_backend: Literal["sqlite", "redis"] = "sqlite"
    database_url: str = Field(default="", repr=False)
    redis_url: str = Field(default="", repr=False)

    # Efficiency (P9): opt-in answer cache.  Off by default to preserve byte-identical baseline behaviour.
    answer_cache: bool = False  # SPEC-GAP-133: exact-match per-workspace answer cache (safe default = off)

    # Cloud deployment (P8, ADR 0016/0017/0018): opt-in; default keeps every pre-P8 behaviour unchanged.
    # Values that could contain user-supplied data (login, account, hostname) are never echoed in errors (review L8).
    deployment_mode: DeploymentMode = "local"
    sso_mode: SsoMode = "off"
    sso_allowed_login: str = Field(default="", repr=False)
    sso_account: str = Field(default="", repr=False)
    public_hostname: str = Field(default="", repr=False)
    sso_diagnostics: bool = False

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _lower(cls, value: str) -> str:
        return str(value).strip().lower()

    @field_validator("sso_allowed_login", mode="before")
    @classmethod
    def _validate_sso_allowed_login(cls, value: str) -> str:
        """Validate format when non-empty; never echo the value (review L8)."""
        s = str(value)
        if s and not _SSO_LOGIN_RE.fullmatch(s):
            raise ValueError(
                "SSO_ALLOWED_LOGIN must be 3-254 characters using only letters, digits, "
                "and the symbols ! # $ % & ' * + . / = ? @ ^ _ ` { | } ~ -"
            )
        return s

    @field_validator("sso_account", mode="before")
    @classmethod
    def _validate_sso_account(cls, value: str) -> str:
        """Validate format when non-empty; never echo the value (review L8)."""
        s = str(value)
        if s:
            from src.passwords import canonical_username

            if canonical_username(s) != s:
                raise ValueError(
                    "SSO_ACCOUNT must be a valid canonical username (a-z, 0-9, dot, dash, underscore; 3-32 chars)."
                )
        return s

    @field_validator("public_hostname", mode="before")
    @classmethod
    def _validate_public_hostname(cls, value: str) -> str:
        """Validate format when non-empty; never echo the value (review L8)."""
        s = str(value)
        if s and not _HOSTNAME_RE.fullmatch(s):
            raise ValueError("PUBLIC_HOSTNAME must be a lowercase ts.net DNS name with no scheme, port, or path.")
        return s

    @field_validator("scan_excluded_risks", mode="before")
    @classmethod
    def _parse_risks(cls, value: object) -> list[str]:
        items = value.split(",") if isinstance(value, str) else list(value)  # type: ignore[call-overload]
        risks = [str(item).strip().upper() for item in items if str(item).strip()]
        unknown = [r for r in risks if r not in _RISKS]
        if unknown:
            raise ValueError(f"unknown risk level(s) {unknown}; use HIGH, MEDIUM and/or LOW")
        return risks

    @model_validator(mode="wrap")
    @classmethod
    def _check_backends(cls, data: Any, handler: ModelWrapValidatorHandler["Settings"]) -> "Settings":
        settings = handler(data)
        problem = _backend_problem(settings) or _cloud_problem(settings)
        if problem is not None:
            # Built by hand so the error carries no `input`: a pydantic error would repeat URLs or SSO values.
            raise ValidationError.from_exception_data(
                "Settings",
                [InitErrorDetails(type=PydanticCustomError("backend_settings", problem), loc=(), input="")],
            )
        return settings


def _backend_problem(settings: Settings) -> str | None:
    """A fixed sentence naming the setting; never the URL, host, user or password."""
    if (settings.vector_store, settings.state_backend) not in (("chroma", "sqlite"), ("pgvector", "redis")):
        return "vector_store and state_backend must be chroma+sqlite (local) or pgvector+redis (server)"
    if settings.vector_store == "pgvector":
        if not _has_scheme(settings.database_url, _PG_SCHEMES):
            return "database_url is required and must start with postgresql:// or postgres://"
        if not _has_scheme(settings.redis_url, _REDIS_SCHEMES):
            return "redis_url is required and must start with redis:// or rediss://"
    return None


def _has_scheme(url: str, schemes: tuple[str, ...]) -> bool:
    return url.startswith(schemes) and " " not in url


def _cloud_problem(settings: Settings) -> str | None:
    """Fixed sentences for cloud-mode settings errors; no SSO value, login or hostname is echoed (review L8)."""
    mode = settings.deployment_mode
    sso = settings.sso_mode

    if mode == "local" and sso != "off":
        return "SSO mode is only available in private_cloud deployment mode."
    if settings.sso_diagnostics and sso != "tailscale":
        return "SSO_DIAGNOSTICS is only allowed when SSO_MODE is tailscale."
    if mode == "private_cloud":
        return _private_cloud_problem(settings, sso)
    return None


def _private_cloud_problem(settings: Settings, sso: str) -> str | None:  # noqa: PLR0911
    """Validation for private_cloud mode fields; no SSO value, login or hostname is echoed (review L8)."""
    if sso != "tailscale":
        return "private_cloud deployment mode requires sso_mode=tailscale."
    if not settings.accounts_enabled:
        return "private_cloud deployment mode requires accounts_enabled=true."
    if settings.vector_store != "chroma" or settings.state_backend != "sqlite":
        return "private_cloud deployment mode requires vector_store=chroma and state_backend=sqlite."
    if not settings.sso_allowed_login or not _SSO_LOGIN_RE.fullmatch(settings.sso_allowed_login):
        return "private_cloud deployment mode requires a valid SSO_ALLOWED_LOGIN."
    from src.passwords import canonical_username

    if not settings.sso_account or canonical_username(settings.sso_account) != settings.sso_account:
        return "private_cloud deployment mode requires a valid SSO_ACCOUNT."
    if not settings.public_hostname or not _HOSTNAME_RE.fullmatch(settings.public_hostname):
        return "private_cloud deployment mode requires a valid PUBLIC_HOSTNAME ending in .ts.net."
    return None


def load_settings() -> Settings:
    return Settings()

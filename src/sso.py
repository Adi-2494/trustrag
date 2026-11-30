"""
Trusted-header SSO for private_cloud mode (ADR 0017, P8-AC2).

Why this module: `tailscale serve` injects an identity header on every request from the owner's
tailnet devices.  `identity_from_headers` extracts and validates the value; `TrustedHeaderLogin`
maps it to the single P6 account through the existing `Authenticator.start_session` interface, so
SSO sessions are ordinary P6 session rows with sha256-hashed tokens and expiry.

Security notes:
- Only `get_all(key)` is used to read the header; `[]` and `.get()` are never called (review M5).
- The identity value is NEVER logged or put into an error message (SPEC-GAP-113, threat 73).
- Comparison is done in constant time with `hmac.compare_digest` after lowercasing (ADR 0017).
"""

import hmac
import logging
import os
from typing import Literal, Protocol

from src.models import SessionInfo

logger = logging.getLogger("trustrag")

# RefusalReason is a string Literal so the diagnostic route can serialise it as JSON without a lookup table.
RefusalReason = Literal["missing", "duplicate", "malformed", "not_allowed", "no_account", "disabled", "mode"]


class IdentityRefused(Exception):
    """The identity header was absent, duplicated, malformed, not on the allow-list, or SSO is off."""

    def __init__(self, reason: RefusalReason) -> None:
        super().__init__(f"SSO identity refused: {reason}")
        self.reason: RefusalReason = reason


class _HasGetAll(Protocol):
    """Minimal interface for the header mapping seam: only `get_all` is called."""

    def get_all(self, key: str) -> list[str]: ...


def _is_valid_identity(value: str) -> bool:
    """True when the identity value is ASCII printable, no comma/whitespace/control, length 1..254."""
    if not value or len(value) > 254:
        return False
    for ch in value:
        code = ord(ch)
        # ASCII printable: 0x21 (!) through 0x7E (~); no space (0x20), comma (0x2C), or control chars
        if code < 0x21 or code > 0x7E or ch == ",":
            return False
    return True


def identity_from_headers(headers: _HasGetAll) -> str:
    """Extract and validate the SSO identity from a header mapping.

    Uses ONLY `get_all(key)` — never `[]` or `.get()` (review M5).
    Case-insensitive duplicate detection: relies on the `get_all` implementation collecting all
    values for the header name case-insensitively (as Streamlit's `st.context.headers.get_all`
    does in production).

    Raises IdentityRefused with the appropriate RefusalReason.
    """
    from src import config  # read at call time so tests can monkeypatch

    header_name = config.SSO_IDENTITY_HEADER

    # Call get_all with the canonical header name.
    # In production (Streamlit st.context.headers), get_all is case-insensitive and returns ALL
    # values for the header regardless of capitalisation in the raw request.
    # With the ASGI raw header list, the mapping is built to merge all case variants.
    # This is the only safe accessor — never use [] or .get() (review M5).
    all_values = headers.get_all(header_name)

    if len(all_values) == 0:
        raise IdentityRefused("missing")
    if len(all_values) > 1:
        raise IdentityRefused("duplicate")

    value = all_values[0]
    if not _is_valid_identity(value):
        raise IdentityRefused("malformed")

    return value


class TrustedHeaderLogin:
    """Maps a validated identity to the configured P6 account and starts a session.

    Implements the ADR 0017 sign-in sequence: allow-list -> single-account rule -> account state ->
    start_session.  Never creates an account.  Logs only the RefusalReason, never the identity value.
    """

    def __init__(self, authenticator: object) -> None:
        from src.interfaces import Authenticator  # local import to avoid circular at module level

        self.authenticator: Authenticator = authenticator  # type: ignore[assignment]

    def login_identity(self, identity: str) -> SessionInfo:
        """Sign in with a pre-validated identity string.

        Raises IdentityRefused on any check failure.  Raises DeploymentRefused when the
        single-account rule is violated at sign-in time (re-checked here per the plan).
        Settings are read from environment at call time so monkeypatch.setenv works in tests.
        """
        # Read settings fresh from environment at call time (allows monkeypatch.setenv in tests).
        sso_mode = os.environ.get("SSO_MODE", "off")
        deployment_mode = os.environ.get("DEPLOYMENT_MODE", "local")

        # Refuse immediately when SSO is not enabled (threat 64).
        # In private_cloud mode, settings validation requires SSO_MODE=tailscale (ADR 0016/0017).
        # So private_cloud is treated as an implicit tailscale SSO mode here.
        sso_active = sso_mode == "tailscale" or deployment_mode == "private_cloud"
        if not sso_active:
            logger.warning("trustrag.auth.sso_refused reason=mode")
            raise IdentityRefused("mode")

        # Allow-list check: compare lowercase with hmac.compare_digest (constant time, ADR 0017).
        allowed = os.environ.get("SSO_ALLOWED_LOGIN", "").lower()
        candidate = identity.lower()
        if not allowed or not hmac.compare_digest(candidate, allowed):
            logger.warning("trustrag.auth.sso_refused reason=not_allowed")
            raise IdentityRefused("not_allowed")

        # Re-check the single-account rule at sign-in time (SPEC-GAP-128, plan 2.4).
        from src import state  # local import keeps the module importable without SQLite at module-load time

        accounts = state.list_accounts()
        sso_account = os.environ.get("SSO_ACCOUNT", "")
        if len(accounts) > 1:
            # Multiple accounts: violates the single-account rule.
            logger.warning("trustrag.auth.sso_refused reason=mode")
            raise IdentityRefused("mode")
        if len(accounts) == 0 or str(accounts[0]["username"]) != sso_account:
            logger.warning("trustrag.auth.sso_refused reason=no_account")
            raise IdentityRefused("no_account")

        account = accounts[0]
        # Account must be enabled.
        if account["disabled"]:
            logger.warning("trustrag.auth.sso_refused reason=disabled")
            raise IdentityRefused("disabled")

        # Delegate session creation to the existing Authenticator interface.
        account_id = str(account["account_id"])
        username = str(account["username"])
        session_info = self.authenticator.start_session(account_id, username)
        logger.info("trustrag.auth.sso_login_succeeded")
        return session_info


def check_identity(headers: _HasGetAll) -> RefusalReason | None:
    """Diagnostic check: validate shape and allow-list; check account state only for the allowed identity.

    Returns None when the identity is allowed and the account is ready, or a RefusalReason otherwise.
    Does NOT start a session.  The identity value is never returned or logged (review L1, threat 73).
    Settings are read from environment at call time.
    """
    from src import state  # read at call time

    # 1. Shape check.
    try:
        identity = identity_from_headers(headers)
    except IdentityRefused as exc:
        return exc.reason  # "missing", "duplicate", or "malformed"

    # 2. Allow-list check (constant time).
    allowed = os.environ.get("SSO_ALLOWED_LOGIN", "").lower()
    if not allowed or not hmac.compare_digest(identity.lower(), allowed):
        return "not_allowed"

    # 3. Account state check — only reached by the allowed identity (review L1).
    # Note: check_identity is only called from the diagnostic route, which is only enabled when
    # SSO_MODE=tailscale (src/ui_server.py).  The "mode" reason is therefore never reachable here
    # and the sso_active check is removed (review L4).
    sso_account = os.environ.get("SSO_ACCOUNT", "")
    accounts = state.list_accounts()
    if len(accounts) != 1 or str(accounts[0]["username"]) != sso_account:
        return "no_account"
    if accounts[0]["disabled"]:
        return "disabled"

    return None

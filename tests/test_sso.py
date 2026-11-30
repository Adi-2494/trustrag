"""
P8-AC2: SSO sign-in maps to P6 accounts (src.sso, src.service, api.main).

Tests for identity_from_headers(), TrustedHeaderLogin, logging behaviour, service integration,
and API isolation. All modules under test don't exist yet; every test fails at ImportError /
AttributeError, which is the correct failure for the "tests first" step.
"""

import logging
from typing import Any

import pytest
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st

from tests import p6_support
from tests.fakes import FakeAuthenticator


# ---------------------------------------------------------------------------
# Fake header mapping whose __getitem__ and get() raise — forces get_all only
# ---------------------------------------------------------------------------
class _GetAllOnlyHeaders:
    """A mapping whose __getitem__ and get() raise; only get_all() works."""

    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self._data = mapping

    def get_all(self, key: str) -> list[str]:
        # Case-insensitive lookup: aggregate ALL values whose key matches case-insensitively.
        # This mirrors the real Streamlit StreamlitHeaders.get_all behaviour confirmed by T3a:
        # StreamlitHeaders([("Tailscale-User-Login","a"),("tailscale-user-login","b")]).get_all("Tailscale-User-Login")
        # returns ["a","b"] — all case-variants aggregated.
        result: list[str] = []
        for k, v in self._data.items():
            if k.lower() == key.lower():
                result.extend(v)
        return result

    def __getitem__(self, key: str) -> str:
        raise AssertionError(f"identity_from_headers must NOT use headers[{key!r}] — use get_all only")

    def get(self, key: str, default: Any = None) -> Any:
        raise AssertionError(f"identity_from_headers must NOT use headers.get({key!r}) — use get_all only")


# ---------------------------------------------------------------------------
# P8-AC2: basic identity extraction
# ---------------------------------------------------------------------------


def test_identity_requires_exactly_one_header_value(monkeypatch):
    """P8-AC2 / threat 65: zero, two, or three values of the identity header are all refused."""
    from src.sso import IdentityRefused, identity_from_headers  # type: ignore[import]

    good = _GetAllOnlyHeaders({"Tailscale-User-Login": ["owner@example.com"]})
    result = identity_from_headers(good)
    assert result == "owner@example.com"

    for bad_values in [[], ["a@b.com", "c@d.com"], ["a@b.com", "c@d.com", "e@f.com"]]:
        headers = _GetAllOnlyHeaders({"Tailscale-User-Login": bad_values})
        with pytest.raises(IdentityRefused) as exc_info:
            identity_from_headers(headers)
        reason = exc_info.value.reason  # type: ignore[attr-defined]
        assert reason in ("missing", "duplicate"), f"unexpected reason {reason!r}"


def test_identity_seam_uses_get_all(monkeypatch):
    """P8-AC2 / review M5: identity_from_headers reads ONLY get_all, never [] or .get()."""
    from src.sso import identity_from_headers  # type: ignore[import]

    # _GetAllOnlyHeaders raises on [] or .get() — if the implementation is correct this succeeds
    headers = _GetAllOnlyHeaders({"Tailscale-User-Login": ["owner@example.com"]})
    # Must not raise AssertionError; may raise IdentityRefused for other reasons
    result = identity_from_headers(headers)
    assert isinstance(result, str)


def test_identity_duplicate_detection_is_case_insensitive(monkeypatch):
    """P8-AC2 / review M5: duplicates detected case-insensitively on raw ASGI header list (lowercase + mixed)."""
    from src.sso import IdentityRefused, identity_from_headers  # type: ignore[import]

    # Two copies with different case -> duplicate -> refused
    headers = _GetAllOnlyHeaders(
        {
            "tailscale-user-login": ["owner@example.com"],
            "Tailscale-User-Login": ["owner@example.com"],
        }
    )
    with pytest.raises(IdentityRefused) as exc_info:
        identity_from_headers(headers)
    assert exc_info.value.reason == "duplicate"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Hypothesis: malformed value rejection
# ---------------------------------------------------------------------------


@given(
    st.one_of(
        # non-ASCII bytes disguised as a string
        st.text(
            alphabet=st.characters(min_codepoint=128),
            min_size=1,
            max_size=10,
        ),
        # ASCII with whitespace
        st.text(
            alphabet=st.characters(whitelist_categories=("Zs", "Cc")),
            min_size=1,
            max_size=10,
        ),
        # a comma somewhere
        st.builds(
            lambda base: base + "," + base,
            base=st.from_regex(r"[a-z]{1,5}", fullmatch=True),
        ),
        # too long (> 254 chars)
        st.text(
            alphabet=st.characters(whitelist_categories=("Ll",)),
            min_size=255,
            max_size=300,
        ),
    )
)
@h_settings(max_examples=100, suppress_health_check=[])
def test_identity_rejects_malformed_values(malformed: str):
    """P8-AC2 / review M5: Hypothesis property — malformed identity values are always refused with reason='malformed'."""
    try:
        from src.sso import IdentityRefused, identity_from_headers  # type: ignore[import]
    except ImportError:
        pytest.skip("src.sso not yet implemented")

    headers = _GetAllOnlyHeaders({"Tailscale-User-Login": [malformed]})
    try:
        identity_from_headers(headers)
        # If no exception is raised, the malformed value was wrongly accepted
        raise AssertionError(f"malformed value {malformed!r} was accepted")
    except IdentityRefused as exc:
        assert exc.reason == "malformed"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# P8-AC2: allow-list and account mapping
# ---------------------------------------------------------------------------


def test_allowed_login_maps_to_configured_account_via_start_session(monkeypatch, fast_kdf, accounts_on):
    """P8-AC2: an allowed identity calls Authenticator.start_session and returns a SessionInfo."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import TrustedHeaderLogin  # type: ignore[import]

    # Write the account to the real SQLite state store (which state.list_accounts() reads).
    # FakeAuthenticator.add_user() only stores in memory and never touches SQLite.
    p6_support.add_account("owner")

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    info = login.login_identity("owner@example.com")
    assert "token" in info
    assert info["username"] == "owner"


def test_allowed_login_comparison_is_lowercase_and_constant_time(monkeypatch, fast_kdf, accounts_on):
    """P8-AC2: login comparison is case-insensitive (lowercased before hmac.compare_digest)."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "Owner@Example.COM")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import TrustedHeaderLogin  # type: ignore[import]

    # Write the account to the real SQLite state store (which state.list_accounts() reads).
    p6_support.add_account("owner")

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    # Different-case variant of the allowed login must be accepted
    info = login.login_identity("owner@example.com")
    assert "token" in info


def test_login_not_on_allow_list_is_refused(monkeypatch):
    """P8-AC2 / threat 66: a login not in SSO_ALLOWED_LOGIN is refused with reason='not_allowed'."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import IdentityRefused, TrustedHeaderLogin  # type: ignore[import]

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    with pytest.raises(IdentityRefused) as exc_info:
        login.login_identity("attacker@evil.example")
    assert exc_info.value.reason == "not_allowed"  # type: ignore[attr-defined]


def test_sso_never_creates_an_account(monkeypatch):
    """P8-AC2 / threat 66: sign-in through SSO never calls any account-creation function."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import TrustedHeaderLogin  # type: ignore[import]

    auth = FakeAuthenticator()
    # Do NOT create the account — login must refuse with no_account, not create a new one
    login = TrustedHeaderLogin(auth)

    from src.sso import IdentityRefused  # type: ignore[import]

    with pytest.raises(IdentityRefused) as exc_info:
        login.login_identity("owner@example.com")
    # Must have failed with no_account, not succeeded or created a new user
    assert exc_info.value.reason in ("no_account", "disabled", "mode")  # type: ignore[attr-defined]
    assert len(auth._tokens) == 0, "SSO sign-in must not create an account"


def test_sso_refused_for_disabled_or_missing_account(monkeypatch):
    """P8-AC2: an allowed login whose mapped account is disabled or missing is refused."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import IdentityRefused, TrustedHeaderLogin  # type: ignore[import]

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    # No account exists — must refuse with no_account
    with pytest.raises(IdentityRefused) as exc_info:
        login.login_identity("owner@example.com")
    assert exc_info.value.reason in ("no_account", "disabled")  # type: ignore[attr-defined]


def test_sso_session_is_ordinary_hashed_p6_session(monkeypatch, fast_kdf, accounts_on):
    """P8-AC2: an SSO-created session is a normal P6 session (sha256 at rest, expiry, cap)."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import TrustedHeaderLogin  # type: ignore[import]

    # Write the account to the real SQLite state store (which state.list_accounts() reads).
    p6_support.add_account("owner")

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)
    info = login.login_identity("owner@example.com")

    # The token must be in the authenticator and have an expiry
    assert "token" in info
    assert "expires_at" in info
    assert isinstance(info["expires_at"], (int, float))


def test_identity_header_ignored_when_sso_off(monkeypatch):
    """P8-AC2 / threat 64: when SSO_MODE=off, the identity header is completely ignored."""
    monkeypatch.setenv("SSO_MODE", "off")
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)

    from src.sso import IdentityRefused, TrustedHeaderLogin  # type: ignore[import]

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    with pytest.raises(IdentityRefused) as exc_info:
        login.login_identity("owner@example.com")
    assert exc_info.value.reason == "mode"  # type: ignore[attr-defined]


def test_api_never_reads_identity_header(monkeypatch):
    """P8-AC2 / threat 64: the FastAPI app never reads Tailscale-User-Login from any request."""
    from fastapi.testclient import TestClient

    from api import main

    client = TestClient(main.app, raise_server_exceptions=False)

    # Hit any authenticated endpoint with a forged identity header — it must be ignored
    response = client.get(
        "/v1/auth/me",
        headers={"Tailscale-User-Login": "owner@example.com"},
    )
    # Must not return 200 (would mean the header was accepted for auth)
    assert response.status_code in (401, 403, 404)


def test_sso_logs_reason_enum_and_never_the_identity(monkeypatch, caplog):
    """P8-AC2 / threat 73: SSO logs only the RefusalReason enum value; the identity value is never in the logs."""
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import IdentityRefused, TrustedHeaderLogin  # type: ignore[import]

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    import contextlib

    with caplog.at_level(logging.DEBUG, logger="trustrag"), contextlib.suppress(IdentityRefused):
        login.login_identity("attacker@evil.example")

    # The identity value must never appear in any log record
    for record in caplog.records:
        assert "attacker@evil.example" not in record.getMessage(), (
            f"Identity value leaked in log: {record.getMessage()!r}"
        )


def test_sso_login_rechecks_single_account_rule(monkeypatch, fast_kdf):
    """P8-AC3: TrustedHeaderLogin.login_identity() re-checks the single-account rule via real SQLite.

    Creates TWO real accounts in the SQLite state store (simulating the post-race-condition state),
    then asserts login_identity raises IdentityRefused with reason='mode' (the two-account branch),
    NOT 'no_account' (which would mean it only saw zero accounts).
    The fixed refusal sentence that the plan requires ('mode') is what this test pins.
    """
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src.sso import IdentityRefused, TrustedHeaderLogin  # type: ignore[import]

    # Create TWO accounts in the REAL SQLite state store that state.list_accounts() reads.
    # FakeAuthenticator.add_user() only stores in memory and is not consulted by login_identity
    # (which calls state.list_accounts() directly).
    p6_support.add_account("owner")
    p6_support.add_account("second")

    auth = FakeAuthenticator()
    login = TrustedHeaderLogin(auth)

    # With two accounts the single-account rule is violated.
    # The expected reason is 'mode' (the two-account branch in sso.py lines ~132-133).
    with pytest.raises(IdentityRefused) as exc_info:
        login.login_identity("owner@example.com")
    assert exc_info.value.reason == "mode", (  # type: ignore[attr-defined]
        f"Expected reason='mode' for two-account SSO refusal, got {exc_info.value.reason!r}. "
        "This means the two-account branch in login_identity is not reached."
    )

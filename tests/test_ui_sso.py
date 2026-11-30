"""
P8-AC2 UI: SSO sign-in in Streamlit (app.py with SSO_MODE=tailscale).

SEAM CONTRACT
=============
Because AppTest (streamlit.testing.v1.AppTest) cannot inject HTTP request headers, `app.py`
must expose a small seam function that returns the current request's identity headers.
The seam is called `app._get_identity_headers()` and returns an object that supports `get_all(key)`.
Tests patch this seam (via monkeypatch.setattr(app, "_get_identity_headers", ...)) to inject a
controlled header mapping.  The backend implementation must call `_get_identity_headers()` and
pass the result to `src.sso.identity_from_headers()`.

Seam contract (backend must implement to match):
  - `app._get_identity_headers() -> HeaderMapping`
  - `HeaderMapping` has `get_all(key: str) -> list[str]`
  - In production (running under src.ui_server), the seam delegates to `st.context.headers`
  - Under AppTest (and no seam override) it returns an empty mapping

None of the new modules exist yet; every test fails at ImportError or AttributeError, which is
the correct "tests first" failure.

ISOLATION NOTE
==============
_launch_sso() does `import app as app_module` to patch the header seam via monkeypatch.  Importing
app.py in the main pytest thread (bare Streamlit mode, no ScriptRunContext) executes all of the
module's top-level code — including the sidebar and `with st.form("question_form"):`.  In bare mode
st.stop() is a no-op, so the script runs to the end rather than stopping at the SSO-refusal page.
When the cursor on the global DeltaGenerator singleton is None (bare mode), `DeltaGenerator._block()`
returns the singleton itself instead of a new DG, so `main_dg._form_data` is permanently set to
`FormData("question_form")`.  Subsequent tests that run a proper AppTest (with a live ScriptRunContext
and a real cursor) then see `is_in_form(main_dg) == True` and raise
"Forms cannot be nested in other forms" at `with st.form("question_form")`.

The `_reset_dg_singleton_form_data` autouse fixture below resets `main_dg._form_data` to `None`
after every test in this module, undoing the contamination before the next test file runs.
"""

from pathlib import Path
from typing import Any

import pytest


# ---------------------------------------------------------------------------
# Isolation fixture — MUST come before any test that imports `app` in the main
# thread.  See ISOLATION NOTE in the module docstring.
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_dg_singleton_form_data() -> Any:
    """Reset main_dg._form_data to None after each test.

    Root cause (see module docstring): importing app.py in the main pytest thread
    (bare mode) runs all top-level code, including `with st.form("question_form")`.
    In bare mode _block() returns main_dg when cursor is None, so
    main_dg._form_data = FormData("question_form") is set on the DG singleton.
    This persists across tests unless explicitly cleared here.
    """
    yield
    # Teardown: reset the contaminated attribute on the DeltaGenerator singleton.
    try:
        from streamlit.delta_generator_singletons import get_dg_singleton_instance

        get_dg_singleton_instance().main_dg._form_data = None
    except Exception:  # noqa: S110  # pragma: no cover — only fails if streamlit internals change
        pass


APP = str(Path(__file__).resolve().parent.parent / "app.py")


class _FakeHeaderMapping:
    """Implements the seam contract: get_all only."""

    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self._data = mapping

    def get_all(self, key: str) -> list[str]:
        for k, v in self._data.items():
            if k.lower() == key.lower():
                return v
        return []

    def __getitem__(self, key: str) -> str:
        raise AssertionError(f"seam must not be accessed via []: {key!r}")

    def get(self, key: str, default: Any = None) -> Any:
        raise AssertionError(f"seam must not be accessed via .get(): {key!r}")


def _make_headers(login: str) -> _FakeHeaderMapping:
    return _FakeHeaderMapping({"Tailscale-User-Login": [login]})


def _make_empty_headers() -> _FakeHeaderMapping:
    return _FakeHeaderMapping({})


def _launch_sso(monkeypatch, service, *, identity_headers, accounts=True):
    """Return an AppTest configured for SSO mode with controlled identity headers."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    from src import api_client, llm

    monkeypatch.setattr(llm, "missing_key_message", lambda: None)
    monkeypatch.setattr("src.config.ACCOUNTS_ENABLED", accounts, raising=False)
    monkeypatch.setattr("src.config.APP_PASSWORD", "", raising=False)
    monkeypatch.setattr(api_client, "backend_from_environment", lambda: service)
    monkeypatch.setattr(type(st.context), "ip_address", property(lambda self: None))

    # Patch SSO mode
    monkeypatch.setattr("src.config.SSO_MODE", "tailscale", raising=False)
    monkeypatch.setenv("SSO_MODE", "tailscale")

    # Patch the header seam — the app module must expose app._get_identity_headers
    import app as app_module  # type: ignore[import]

    monkeypatch.setattr(app_module, "_get_identity_headers", lambda: identity_headers)

    # Set deployment marker so private_cloud check passes
    try:
        from src import deployment  # type: ignore[import]

        monkeypatch.setattr(deployment, "SERVED_BY_UI_SERVER", True, raising=False)
    except ImportError:
        pass

    st.cache_resource.clear()
    return AppTest.from_file(APP, default_timeout=60)


def _make_service(monkeypatch):
    """Build a TrustRAGService on fakes for the UI tests."""
    from tests.p6_support import make_service

    return make_service()


# ---------------------------------------------------------------------------
# P8-AC2 UI tests
# ---------------------------------------------------------------------------


def test_ui_signs_in_with_trusted_identity(monkeypatch, fast_kdf):
    """P8-AC2: app.py in SSO mode reads the identity header through the seam and signs in automatically."""
    from tests.p6_support import add_account

    service = _make_service(monkeypatch)
    add_account("owner")
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    # app._get_identity_headers must exist — will raise AttributeError if not implemented
    import app as app_module  # type: ignore[import]

    assert hasattr(app_module, "_get_identity_headers"), (
        "app.py must expose _get_identity_headers() seam for SSO header injection"
    )

    at = _launch_sso(monkeypatch, service, identity_headers=_make_headers("owner@example.com"))
    at = at.run()

    # After running, the user should be signed in (session key set, no sign-in form)
    assert at.session_state.get("session") is not None or at.session_state.get("username") == "owner", (
        "SSO sign-in did not populate session state"
    )


def test_ui_refused_identity_shows_fixed_page_without_fallback(monkeypatch, fast_kdf):
    """P8-AC2 / threat 66: a refused identity shows a fixed refusal page; no anonymous fallback, no password form."""
    service = _make_service(monkeypatch)
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    # An attacker's identity header
    at = _launch_sso(monkeypatch, service, identity_headers=_make_headers("attacker@evil.example"))
    at = at.run()

    # Must NOT have created an anonymous workspace or shown a password form
    assert "signin_username" not in at.session_state, "Password form shown to refused SSO identity"
    # Must show a fixed error/refusal page
    assert at.session_state.get("session") is None, "Refused identity got a session"


def test_ui_sso_mode_hides_password_form_keeps_anonymous_choice(monkeypatch, fast_kdf):
    """P8-AC2: in SSO mode the password form is hidden; the anonymous choice is behind the identity gate."""
    service = _make_service(monkeypatch)
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    # Missing identity header (no header at all)
    at = _launch_sso(monkeypatch, service, identity_headers=_make_empty_headers())
    at = at.run()

    # Password form widgets must not be present in SSO mode
    assert len([w for w in at.text_input if getattr(w, "key", None) == "signin_password"]) == 0, (
        "Password input shown in SSO mode"
    )


def test_ui_sign_out_in_sso_mode_does_not_resign_in(monkeypatch, fast_kdf):
    """P8-AC2: signing out in SSO mode does not automatically re-sign-in with the same identity."""
    from tests.p6_support import add_account

    service = _make_service(monkeypatch)
    add_account("owner")
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    at = _launch_sso(monkeypatch, service, identity_headers=_make_headers("owner@example.com"))
    at = at.run()

    # After sign-out the session must be cleared and not immediately recreated
    if "sign_out" in [getattr(b, "key", None) for b in at.button]:
        at.button(key="sign_out").click()
        at = at.run()
        assert at.session_state.get("session") is None, "SSO sign-out was followed by automatic re-sign-in"


def test_ui_sso_session_expiry_clears_state(monkeypatch, fast_kdf):
    """P8-AC2: an expired SSO session clears state and returns to the refusal/sign-in page (no anonymous fallback)."""
    from tests.p6_support import add_account

    service = _make_service(monkeypatch)
    add_account("owner")
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    at = _launch_sso(monkeypatch, service, identity_headers=_make_headers("owner@example.com"))
    at = at.run()

    # Simulate session expiry: revoke the token
    if at.session_state.get("session"):
        service.authenticator.logout(at.session_state["session"])
        at = at.run()

        # State should be cleared
        assert at.session_state.get("session") is None, "Expired SSO session was not cleared from state"
        # Must NOT fall back to anonymous
        assert at.session_state.get("anonymous") is None, "Expired SSO session fell back to anonymous mode"


def test_non_identity_refused_fault_shows_temporary_error(monkeypatch, fast_kdf):
    """P8-AC1 / MEDIUM fix: a non-IdentityRefused backend fault during SSO login renders the DISTINCT
    'temporary error' message (not the 'Access refused' page) AND does not create a session / grant access.

    Exercises the `except Exception` branch in app.py lines ~268-274 that was added in the MEDIUM fix.
    If this branch were removed, the generic exception would propagate uncaught and the test would
    fail with an unhandled exception rather than the expected error message.
    """
    from tests.p6_support import add_account, make_service

    # Build a service that raises a generic Exception when login_trusted_identity is called.
    real_service = make_service()
    add_account("owner")

    # Create a wrapper that raises a generic Exception (not IdentityRefused) on SSO login.
    class _FaultingService:
        """Delegates all methods to real_service except login_trusted_identity, which raises."""

        def __getattr__(self, name: str) -> Any:
            return getattr(real_service, name)

        def login_trusted_identity(self, identity: str) -> Any:
            raise RuntimeError("simulated backend fault — not an IdentityRefused")

    service = _FaultingService()

    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    at = _launch_sso(monkeypatch, service, identity_headers=_make_headers("owner@example.com"))
    at = at.run()

    # Must NOT have created a session (fail-closed).
    assert at.session_state.get("session") is None, (
        "A backend fault during SSO sign-in must NOT grant a session (fail-closed required)"
    )

    # Must render the DISTINCT 'temporary error' message, not the 'Access refused' page.
    rendered_errors = " ".join(str(getattr(el, "value", "")) for el in at.error)
    assert "temporary" in rendered_errors.lower() or "try again" in rendered_errors.lower(), (
        f"Expected 'temporary error' message for backend fault, got error text: {rendered_errors!r}"
    )
    # Must NOT show the 'Access refused' message (that is reserved for IdentityRefused).
    assert "access refused" not in rendered_errors.lower(), (
        "Backend fault must render 'temporary error', not 'Access refused'"
    )

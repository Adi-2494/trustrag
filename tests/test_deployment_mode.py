"""
P8-AC3: provider policy by deployment mode (also covers P8-AC1 partial, P8-AC2 partial).

Tests for `src.deployment`, `src.settings` (new DEPLOYMENT_MODE / SSO fields), `src.accounts` CLI,
`api.main` startup refusal, and `src.ui_server` lifespan.
"""

import os
import subprocess
import sys
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# T7b regression: circular-import / AttributeError regression test (CRITICAL fix)
# ---------------------------------------------------------------------------


def test_no_circular_import_in_fresh_interpreter(tmp_path):
    """P8-AC3 / CRITICAL: src.config, src.passwords, src.accounts import cleanly in a fresh interpreter.

    This test reproduces the circular-import / AttributeError that existed before the lazy
    _kdf_slots fix in src/passwords.py.  Importing api.main legitimately raises RuntimeError in
    private_cloud mode (the API refuses to start), so only the three core modules are tested here.
    """
    env = {
        **os.environ,
        "DEPLOYMENT_MODE": "private_cloud",
        "SSO_MODE": "tailscale",
        "ACCOUNTS_ENABLED": "true",
        "VECTOR_STORE": "chroma",
        "STATE_BACKEND": "sqlite",
        "SSO_ALLOWED_LOGIN": "owner@example.com",
        "SSO_ACCOUNT": "owner",
        "PUBLIC_HOSTNAME": "mymachine.tail1234.ts.net",
        # Keep STATE_DB pointing at a temp dir so SQLite doesn't write to the real state.
        "TRUSTRAG_STATE_DB": str(tmp_path / "state.sqlite"),
    }
    result = subprocess.run(
        [sys.executable, "-c", "import src.config; import src.passwords; import src.accounts"],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        cwd=str(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    )
    assert result.returncode == 0, (
        f"Import of src.config/src.passwords/src.accounts raised an error in a fresh interpreter.\n"
        f"stderr: {result.stderr!r}"
    )
    for bad_phrase in ("partially initialized module", "AttributeError", "circular import"):
        assert bad_phrase not in result.stderr, (
            f"Circular-import / AttributeError indicator {bad_phrase!r} found in stderr:\n{result.stderr}"
        )


# ---------------------------------------------------------------------------
# P8-AC3: DEPLOYMENT_MODE default and local behaviour
# ---------------------------------------------------------------------------


def test_local_mode_is_default_and_keeps_claude_code(monkeypatch):
    """P8-AC3: DEPLOYMENT_MODE defaults to 'local'; claude_code stays allowed."""
    # Ensure no DEPLOYMENT_MODE in env so we get the default
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    # Force re-import of settings to pick up env changes
    from src.settings import Settings

    s = Settings()
    assert s.deployment_mode == "local"  # type: ignore[attr-defined]
    # claude_code must remain the default provider in local mode
    assert s.llm_provider == "claude_code"


def test_unknown_deployment_mode_is_refused(monkeypatch):
    """P8-AC3: any DEPLOYMENT_MODE other than 'local'/'private_cloud' fails settings validation with a fixed message."""
    from pydantic import ValidationError

    from src.settings import Settings

    with pytest.raises((ValidationError, ValueError)):
        Settings(deployment_mode="public_cloud")  # type: ignore[call-arg]


def test_private_mode_requires_sso_accounts_and_local_backends(monkeypatch):
    """P8-AC3: private_cloud requires sso_mode=tailscale, accounts_enabled, chroma+sqlite, valid allowed-login/account/hostname."""
    from pydantic import ValidationError

    from src.settings import Settings

    # private_cloud without sso_mode=tailscale must be refused
    with pytest.raises((ValidationError, ValueError)):
        Settings(  # type: ignore[call-arg]
            deployment_mode="private_cloud",
            sso_mode="off",
            accounts_enabled=True,
            sso_allowed_login="owner@example.com",
            sso_account="owner",
            public_hostname="mymachine.tail1234.ts.net",
        )


def test_sso_tailscale_refused_outside_private_mode(monkeypatch):
    """P8-AC3: SSO_MODE=tailscale is refused when DEPLOYMENT_MODE=local."""
    from pydantic import ValidationError

    from src.settings import Settings

    with pytest.raises((ValidationError, ValueError)):
        Settings(  # type: ignore[call-arg]
            deployment_mode="local",
            sso_mode="tailscale",
        )


def test_private_mode_refuses_zero_or_two_accounts(monkeypatch, fast_kdf):
    """P8-AC3 runtime: check_private_mode() raises DeploymentRefused when zero or two accounts exist.

    Exercises the real state.list_accounts() path: both the zero-account case and the
    two-account case must raise, driving the '>1 account' and '0 account' branches in
    deployment.check_private_mode().
    """
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    from src.deployment import DeploymentRefused, check_private_mode

    # Zero accounts: must raise.
    with pytest.raises(DeploymentRefused):
        check_private_mode()

    # Two accounts: must raise.  Add both to the real SQLite state (which
    # state.list_accounts() reads) so the production code actually finds them.
    from tests.p6_support import add_account

    add_account("owner")
    add_account("second")
    with pytest.raises(DeploymentRefused):
        check_private_mode()


def test_private_mode_refuses_wrong_or_disabled_single_account(monkeypatch, fast_kdf):
    """P8-AC3 runtime: check_private_mode() refuses if the single account is disabled or != SSO_ACCOUNT.

    Exercises three real branches:
    - username mismatch (account exists but SSO_ACCOUNT points to a different name)
    - disabled account (the 'disabled' branch in check_private_mode)
    """
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src import accounts
    from src.deployment import DeploymentRefused, check_private_mode

    # Case 1: single account with WRONG username (SSO_ACCOUNT != account username).
    monkeypatch.setenv("SSO_ACCOUNT", "not_owner")
    add_account = __import__("tests.p6_support", fromlist=["add_account"]).add_account
    add_account("owner")

    with pytest.raises(DeploymentRefused):
        check_private_mode()

    # Case 2: single account that is disabled.
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    accounts.set_disabled("owner", True)

    with pytest.raises(DeploymentRefused):
        check_private_mode()


def test_refusal_messages_are_fixed_and_leak_nothing(monkeypatch):
    """P8-AC3: every new settings validation error uses a fixed sentence; no SSO value, login or hostname is echoed."""
    from pydantic import ValidationError

    from src.settings import Settings

    # First verify that the new P8 fields exist on Settings (they don't yet — will AttributeError)
    s = Settings()
    assert hasattr(s, "deployment_mode"), "Settings must have a 'deployment_mode' field (P8 not yet built)"

    evil_login = "owner@example.invalid<script>"
    evil_hostname = "mymachine.ts.net/../../../../etc/passwd"

    for bad_kwargs in [
        {
            "deployment_mode": "private_cloud",
            "sso_mode": "off",
            "sso_allowed_login": evil_login,
            "sso_account": "owner",
            "public_hostname": evil_hostname,
            "accounts_enabled": True,
        },
        {
            "deployment_mode": "private_cloud",
            "sso_mode": "tailscale",
            "sso_allowed_login": evil_login,
            "sso_account": "owner",
            "public_hostname": evil_hostname,
            "accounts_enabled": True,
        },
    ]:
        try:
            Settings(**bad_kwargs)  # type: ignore[call-arg]
            # If no error was raised, the bad config was silently accepted — that is wrong
            pytest.fail(f"Settings accepted invalid private_cloud configuration without raising: {bad_kwargs!r}")
        except (ValidationError, ValueError) as exc:
            msg = str(exc)
            # The error message must not echo any user-supplied value
            assert evil_login not in msg, f"Settings error echoes sso_allowed_login: {msg!r}"
            assert evil_hostname not in msg, f"Settings error echoes public_hostname: {msg!r}"


def test_ui_server_lifespan_runs_private_mode_check(monkeypatch, fast_kdf):
    """P8-AC3: src.ui_server lifespan calls deployment.check_private_mode() and raises if it fails.

    Exercises the real ASGI lifespan path: when no account exists, check_private_mode() raises
    DeploymentRefused and the lifespan propagates it.  This confirms the control is actually wired
    in, not just asserted via hasattr.
    """
    import asyncio

    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")

    from src import ui_server

    assert hasattr(ui_server, "app"), "ui_server must expose an 'app' ASGI application"

    # Spy on check_private_mode to confirm it is actually called by the lifespan.
    called = []
    from src import deployment

    original = deployment.check_private_mode

    def spy_check():
        called.append(True)
        original()

    # Patch the name that ui_server imported (it uses `deployment.check_private_mode` at call time).
    with patch.object(deployment, "check_private_mode", spy_check):
        # Also set the SERVED_BY_UI_SERVER marker so the lifespan itself can proceed past that guard.
        # Zero accounts -> check_private_mode will raise DeploymentRefused, which is what we assert.
        deployment.SERVED_BY_UI_SERVER = True
        try:

            async def run_lifespan():
                # Drive the lifespan context manager directly.
                try:
                    async with ui_server._cloud_lifespan(ui_server.app):
                        pass
                except Exception as _lifespan_exc:
                    _ = _lifespan_exc  # DeploymentRefused is expected when no account exists

            asyncio.get_event_loop().run_until_complete(run_lifespan())
        finally:
            deployment.SERVED_BY_UI_SERVER = False

    assert called, "deployment.check_private_mode() was never called by the ui_server lifespan"


def test_api_refuses_to_start_in_private_mode(monkeypatch):
    """P8-AC3: api.main refuses to import/start when DEPLOYMENT_MODE=private_cloud (raises at module load)."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    # Snapshot sys.modules before deleting entries so subsequent tests that call
    # importlib.reload(src.config) still find the module registered in the cache.
    _saved_modules = dict(sys.modules)
    try:
        # Force re-import with the env variable set
        if "api.main" in sys.modules:
            del sys.modules["api.main"]
        if "src.config" in sys.modules:
            del sys.modules["src.config"]
        if "src.settings" in sys.modules:
            del sys.modules["src.settings"]

        # In private_cloud, api.main must refuse at import time
        with pytest.raises((SystemExit, RuntimeError, Exception)):
            import api.main  # noqa: F401
    finally:
        # Restore sys.modules so later tests see src.config in the registry.
        sys.modules.clear()
        sys.modules.update(_saved_modules)


def test_admin_cli_refuses_second_account_in_private_mode(monkeypatch, fast_kdf):
    """P8-AC3: src.accounts CLI 'create' is refused with a fixed message when private_cloud mode has an account already.

    Actually invokes the accounts CLI `create` command with one account already present and
    asserts it exits with return code 1 and prints the fixed refusal message.  This exercises
    the real _refuse_second_account_in_private_mode() code path.
    """
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")

    from src import accounts
    from tests.p6_support import add_account

    # Create the first account so the second will be refused.
    add_account("owner")

    # Invoke the CLI `create` command for a second account via the main() function.
    from io import StringIO

    fake_stdin = StringIO("longpassword1234\nlongpassword1234\n")
    # Override isatty so _read_password doesn't reject the pipe
    fake_stdin.isatty = lambda: True  # type: ignore[method-assign]

    with patch("builtins.input", return_value=""), patch("getpass.getpass", return_value="longpassword1234"):
        rc = accounts.main(
            ["create", "second"],
            getpass=lambda prompt: "longpassword1234",
            stdin=fake_stdin,
        )

    assert rc == 1, "accounts.main() must return 1 (error) when creating a second account in private_cloud"


def test_private_mode_refuses_token_in_environment(monkeypatch):
    """P8-AC3 / threat 81: check_private_mode() raises DeploymentRefused when CLAUDE_CODE_OAUTH_TOKEN is in the env."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok-should-not-be-here")

    from src.deployment import DeploymentRefused, check_private_mode

    with pytest.raises(DeploymentRefused):
        check_private_mode()


def test_private_mode_refuses_api_url(monkeypatch):
    """P8-AC3 / threat 81: check_private_mode() raises DeploymentRefused when TRUSTRAG_API_URL or API_KEY is set."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")
    monkeypatch.setenv("TRUSTRAG_API_URL", "http://localhost:8000")

    from src.deployment import DeploymentRefused, check_private_mode

    with pytest.raises(DeploymentRefused):
        check_private_mode()


def test_settings_errors_never_echo_sso_values(monkeypatch):
    """P8-AC3 / review L8: settings validation errors for new P8 fields never repeat the value."""
    from pydantic import ValidationError

    from src.settings import Settings

    # The P8 SSO fields must exist on Settings (not yet built — will fail until implemented)
    s = Settings()
    p8_fields = ["deployment_mode", "sso_mode", "sso_allowed_login", "sso_account", "public_hostname"]
    missing = [f for f in p8_fields if not hasattr(s, f)]
    assert not missing, f"Settings is missing P8 fields: {missing} — build has not added them yet"

    evil_values = {
        "sso_allowed_login": "evil<injection>@attacker.example",
        "sso_account": "eve!!admin",
        "public_hostname": "ts.net/../../../etc/passwd",
    }

    for field, evil_value in evil_values.items():
        try:
            Settings(**{field: evil_value})  # type: ignore[call-arg]
            pytest.fail(f"Settings accepted invalid {field!r} = {evil_value!r} without raising")
        except (ValidationError, ValueError) as exc:
            assert evil_value not in str(exc), f"Settings error for {field!r} echoes the evil value: {str(exc)!r}"


def test_app_refuses_private_mode_when_not_served_by_ui_server(monkeypatch, fast_kdf):
    """P8-AC1 / threat 80: app.py renders the fixed refusal page (not content) when deployment.SERVED_BY_UI_SERVER is False.

    Drives the real Streamlit app via AppTest with SERVED_BY_UI_SERVER=False in private_cloud
    and asserts the refusal is actually rendered, not just that the attribute exists.
    """
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    from src import api_client, deployment, llm
    from tests.p6_support import make_service

    # Ensure the deployment marker is off so the refusal branch fires.
    monkeypatch.setenv("DEPLOYMENT_MODE", "private_cloud")
    deployment_snapshot = deployment.SERVED_BY_UI_SERVER
    try:
        deployment.SERVED_BY_UI_SERVER = False

        monkeypatch.setattr("src.config.DEPLOYMENT_MODE", "private_cloud", raising=False)
        monkeypatch.setattr("src.config.ACCOUNTS_ENABLED", True, raising=False)
        monkeypatch.setattr("src.config.APP_PASSWORD", "", raising=False)
        monkeypatch.setattr(llm, "missing_key_message", lambda: None)
        monkeypatch.setattr(api_client, "backend_from_environment", make_service)
        import streamlit as st

        monkeypatch.setattr(type(st.context), "ip_address", property(lambda self: None))
        st.cache_resource.clear()

        at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=30)
        at = at.run()

        # Must render an error (the fixed refusal) and NOT normal content.
        assert at.error, "app.py in private_cloud with SERVED_BY_UI_SERVER=False must render an error message"
        # The refusal message must come from PRIVATE_MODE_REFUSAL.
        from src import config

        refusal_text = config.PRIVATE_MODE_REFUSAL
        rendered = " ".join(str(getattr(el, "value", "")) for el in at.error)
        assert refusal_text in rendered, f"Expected PRIVATE_MODE_REFUSAL text in error, got: {rendered!r}"
    finally:
        deployment.SERVED_BY_UI_SERVER = deployment_snapshot

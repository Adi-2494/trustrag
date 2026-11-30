"""
ADR 0016 runtime enforcement: private_cloud mode must only run through the cloud UI server.

Why this module: `app.py` is also the Dockerfile CMD entry point, so `streamlit run app.py` can start
the UI without the ASGI middleware or the lifespan check that enforces the single-account rule.  This
module provides the in-process marker (`SERVED_BY_UI_SERVER`) that `app.py` checks, and
`check_private_mode()` which the lifespan and `app.py` both call.  The local/default path (DEPLOYMENT_MODE
= "local") is a no-op here.
"""

import os

# Set to True by src/ui_server.py BEFORE the st.App is built, in the same process.
# Never set via an environment variable (which any subprocess could forge).
SERVED_BY_UI_SERVER: bool = False


class DeploymentRefused(Exception):
    """The runtime environment violates the ADR 0016 constraints; message is a fixed sentence."""


# Environment variables that must NOT be set (non-empty) when running in private_cloud mode (SPEC-GAP-122).
# The token must be the mounted file; the UI must use the in-process service; the API does not run.
_FORBIDDEN_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "TRUSTRAG_API_URL", "API_KEY")
# With claude_code provider, these additional vars are also forbidden.
_FORBIDDEN_WITH_CLAUDE_CODE = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

_REFUSAL = (
    "private_cloud mode detected a forbidden environment variable; "
    "use the mounted token file and the in-process service only."
)


def check_private_mode() -> None:
    """Enforce ADR 0016 runtime rules for private_cloud; no-op in local mode.

    Raises DeploymentRefused when:
    - The runtime environment has a forbidden variable set (non-empty).
    - The state backend has zero or more than one account (single-account rule).
    - The single account is disabled or its username does not equal SSO_ACCOUNT.

    Called from the ui_server lifespan and from app.py once per process.
    Settings are read from environment at call time so monkeypatch.setenv works in tests.
    """
    # Read deployment mode directly from environment at call time (allows monkeypatch.setenv in tests).
    deployment_mode = os.environ.get("DEPLOYMENT_MODE", "local")
    if deployment_mode != "private_cloud":
        return

    # 1. Forbidden environment variables (review M4, SPEC-GAP-122).
    for var in _FORBIDDEN_VARS:
        if os.environ.get(var, ""):
            raise DeploymentRefused(_REFUSAL)

    # With claude_code provider, also check the additional vars.
    llm_provider = os.environ.get("LLM_PROVIDER", "claude_code")
    if llm_provider == "claude_code":
        for var in _FORBIDDEN_WITH_CLAUDE_CODE:
            if os.environ.get(var, ""):
                raise DeploymentRefused(_REFUSAL)

    # 2. Single-account rule (ADR 0016): exactly one account, enabled, equal to SSO_ACCOUNT.
    from src import state  # local import keeps the module importable without SQLite at module-load time

    # ADR 0016 fixed refusal sentence — same message for all account-condition failures so the
    # sub-condition (count, disabled, username mismatch) is not revealed to log readers (review L3).
    _account_refusal = (
        "This deployment mode needs exactly one enabled account that matches SSO_ACCOUNT. See the deployment guide."
    )
    accounts = state.list_accounts()
    if len(accounts) != 1:
        raise DeploymentRefused(_account_refusal)
    account = accounts[0]
    if account["disabled"]:
        raise DeploymentRefused(_account_refusal)
    sso_account = os.environ.get("SSO_ACCOUNT", "")
    if str(account["username"]) != sso_account:
        raise DeploymentRefused(_account_refusal)

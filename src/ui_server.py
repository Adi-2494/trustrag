"""
Cloud UI server entry point for private_cloud mode (P8-AC1, ADR 0016/0017/0018).

Why this module: `streamlit run app.py` (the Dockerfile CMD) cannot serve private_cloud mode
because it bypasses the ASGI security middleware and the deployment lifespan check.  This module
wraps `app.py` as a Streamlit ASGI app under uvicorn with:
  - `SecurityMiddleware` for Origin enforcement and security headers.
  - A startup lifespan that calls `deployment.check_private_mode()`.
  - An optional diagnostic identity route (`GET /_trustrag/identity`) only when
    `SSO_MODE=tailscale` and `SSO_DIAGNOSTICS=true`.

T3a finding (SPEC-GAP-138, resolved): `server.enableCORS=false` is set here programmatically so
that our middleware is the sole Origin gate.  The local `.streamlit/config.toml` is NOT changed
and the local shape is unaffected.

Usage (cloud shape, docker-compose.cloud.yml):
    uvicorn src.ui_server:app --host 0.0.0.0 --port 7860 --no-proxy-headers
"""

import contextlib
import os
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from src import deployment
from src.web_security import SecurityMiddleware

# Disable Streamlit's own CORS so our middleware is the sole Origin gate (SPEC-GAP-138, T3a).
# This does NOT change .streamlit/config.toml; the local shape is unaffected.
# Set BEFORE importing st.App so Streamlit reads this configuration at App construction.
os.environ.setdefault("STREAMLIT_SERVER_ENABLE_CORS", "false")

from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from streamlit.starlette import App

_SCRIPT_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


@contextlib.asynccontextmanager
async def _cloud_lifespan(app_instance: Any) -> AsyncGenerator[None, None]:
    """Startup lifespan: set the in-process marker and enforce ADR 0016 runtime rules.

    Setting `SERVED_BY_UI_SERVER = True` here (in the lifespan, not at module level) ensures
    the flag is only True when the app is actually being served by this ASGI server — not merely
    imported. The lifespan runs before any request is handled, so `app.py` always sees True
    when rendering in private_cloud mode (plan 2.4, review M2, SPEC-GAP-120).
    """
    # Set the in-process marker BEFORE accepting any requests (plan 2.4, review M2).
    deployment.SERVED_BY_UI_SERVER = True
    deployment.check_private_mode()  # raises DeploymentRefused if the environment is not valid
    try:
        yield
    finally:
        pass  # marker stays True for the duration of the process


async def _identity_handler(request: Request) -> Response:
    """GET /_trustrag/identity — diagnostic route.

    Only active when SSO_MODE=tailscale AND SSO_DIAGNOSTICS=true (review L1, SPEC-GAP-124).
    Reports whether the requesting identity is allowed; never returns the identity value.
    Checks are in order: shape, allow-list, then account state (only for the allowed identity).
    No session is created.
    """
    from src.sso import check_identity

    # Check env at request time (not import time) so that tests can monkeypatch
    sso_mode = os.environ.get("SSO_MODE", "off")
    sso_diagnostics = os.environ.get("SSO_DIAGNOSTICS", "false").lower() in ("1", "true", "yes")

    # Also check config attrs (which tests may monkeypatch via monkeypatch.setattr)
    with contextlib.suppress(Exception):
        from src import config as _cfg

        if hasattr(_cfg, "SSO_MODE"):
            sso_mode = str(getattr(_cfg, "SSO_MODE", sso_mode))
        if hasattr(_cfg, "SSO_DIAGNOSTICS"):
            sso_diagnostics = bool(getattr(_cfg, "SSO_DIAGNOSTICS", sso_diagnostics))

    if sso_mode != "tailscale" or not sso_diagnostics:
        return Response(status_code=404)

    # Build a header mapping from the raw ASGI headers for the SSO seam.
    class _ASGIHeaders:
        """Wraps raw ASGI headers with a case-insensitive get_all(key) method."""

        def __init__(self, raw: list[tuple[bytes, bytes]]) -> None:
            self._raw = raw

        def get_all(self, key: str) -> list[str]:
            key_lower = key.lower().encode()
            result = []
            for k, v in self._raw:
                if k.lower() == key_lower:
                    result.append(v.decode("latin-1"))
            return result

    raw_headers: list[tuple[bytes, bytes]] = list(request.scope.get("headers", []))
    headers_obj = _ASGIHeaders(raw_headers)

    reason = check_identity(headers_obj)
    if reason is None:
        return JSONResponse({"identity": "allowed"}, status_code=200)
    else:
        return JSONResponse({"identity": "refused", "reason": reason}, status_code=403)


def _build_routes() -> list[Route]:
    """Build the route list; the diagnostic route is included only when SSO is configured."""
    # Always include identity handler; it checks env at request time.
    # (Plan: route exists only when SSO_MODE=tailscale AND SSO_DIAGNOSTICS=true; the handler
    # returns 404 when those conditions are not met, so the route is always present but inactive.)
    return [Route("/_trustrag/identity", _identity_handler, methods=["GET"])]


# Build the ASGI application.
app = App(
    _SCRIPT_PATH,
    middleware=[Middleware(SecurityMiddleware)],
    routes=_build_routes(),
    lifespan=_cloud_lifespan,
)

"""
P8-AC1 / P8-AC2: src.ui_server ASGI app — security middleware wrapping, cross-origin WebSocket,
diagnostic identity route.

The module under test (src.ui_server) does not exist yet; every test fails at ImportError /
AttributeError, which is the correct "tests first" failure mode.
"""

import asyncio
import json

PUBLIC_HOSTNAME = "mymachine.tail1234.ts.net"


def _make_ui_server_app(monkeypatch):
    """Return the st.App ASGI application from src.ui_server, with mocked Streamlit internals."""
    monkeypatch.setattr("src.config.PUBLIC_HOSTNAME", PUBLIC_HOSTNAME, raising=False)
    monkeypatch.setenv("PUBLIC_HOSTNAME", PUBLIC_HOSTNAME)

    # src.ui_server does not exist yet — this import will fail
    from src import ui_server  # type: ignore[import]

    assert hasattr(ui_server, "app"), "src.ui_server must expose an 'app' ASGI application"
    return ui_server.app


async def _send_http(app, method="GET", path="/", headers=None):
    headers = headers or []
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": headers,
    }
    status_code = None
    response_headers = []
    body_parts: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status_code, response_headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            response_headers = message.get("headers", [])
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, response_headers, b"".join(body_parts)


async def _send_websocket(app, path="/_stcore/stream", headers=None):
    headers = headers or []
    scope = {
        "type": "websocket",
        "path": path,
        "query_string": b"",
        "headers": headers,
    }
    closed_before_accept = False
    accepted = False
    close_code = None

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        nonlocal closed_before_accept, accepted, close_code
        if message["type"] == "websocket.close":
            closed_before_accept = not accepted
            close_code = message.get("code", 1008)
        elif message["type"] == "websocket.accept":
            accepted = True

    await app(scope, receive, send)
    return closed_before_accept, close_code


def _get_header(response_headers, name):
    name_lower = name.lower().encode()
    return [v.decode() for k, v in response_headers if k.lower() == name_lower]


# ---------------------------------------------------------------------------
# P8-AC1 UI server tests
# ---------------------------------------------------------------------------


def test_ui_server_wraps_streamlit_with_security_middleware(monkeypatch):
    """P8-AC1: /_stcore/health (or any HTTP endpoint) has the security headers when served by ui_server."""
    app = _make_ui_server_app(monkeypatch)

    # src.ui_server not built yet — this will raise ImportError
    # If it somehow builds: check that security headers are present
    _status, headers, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(
            app,
            path="/_stcore/health",
            headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())],
        )
    )
    hsts = _get_header(headers, "strict-transport-security")
    assert hsts, "Security headers not present on /_stcore/health — SecurityMiddleware not wrapping st.App"


def test_ui_server_closes_cross_origin_websocket_on_stcore_stream(monkeypatch):
    """P8-AC1 / threat 67 / review M5: cross-origin WebSocket on the real /_stcore/stream is closed before accept."""
    app = _make_ui_server_app(monkeypatch)

    closed_before, _code = asyncio.get_event_loop().run_until_complete(
        _send_websocket(
            app,
            path="/_stcore/stream",
            headers=[(b"origin", b"https://evil.example")],
        )
    )
    assert closed_before, "Cross-origin WebSocket on /_stcore/stream was not closed before accept"


# ---------------------------------------------------------------------------
# P8-AC2 diagnostic route tests
# ---------------------------------------------------------------------------


def test_identity_route_reports_without_session_or_value(monkeypatch):
    """P8-AC2: GET /_trustrag/identity with SSO_DIAGNOSTICS=true returns allowed/refused reason; no session created, no identity value in body."""
    monkeypatch.setenv("SSO_MODE", "tailscale")
    monkeypatch.setenv("SSO_DIAGNOSTICS", "true")
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setattr("src.config.SSO_MODE", "tailscale", raising=False)
    monkeypatch.setattr("src.config.SSO_DIAGNOSTICS", True, raising=False)

    app = _make_ui_server_app(monkeypatch)

    # Request from the allowed identity
    status, _, body = asyncio.get_event_loop().run_until_complete(
        _send_http(
            app,
            path="/_trustrag/identity",
            headers=[
                (b"tailscale-user-login", b"owner@example.com"),
                (b"origin", f"https://{PUBLIC_HOSTNAME}".encode()),
            ],
        )
    )
    assert status in (200, 403), f"Unexpected status from identity route: {status}"
    parsed = json.loads(body)
    assert "identity" in parsed, f"Response missing 'identity' field: {parsed!r}"
    # The identity value itself must NOT be in the response
    assert "owner@example.com" not in body.decode(), "Identity route echoed the identity value in the response"
    # Regardless of outcome, no session was created by this call (the session state is not inspected here
    # because we're at the ASGI level, but the check_identity function must not call start_session)


def test_identity_route_absent_when_sso_off_or_diagnostics_off(monkeypatch):
    """P8-AC2 / threat 82: the identity route returns 404 when SSO_MODE=off or SSO_DIAGNOSTICS=false."""
    import sys

    # Snapshot sys.modules *before* we start deleting entries so we can restore
    # them on teardown.  Without this, any test that runs after us and calls
    # importlib.reload(src.config) fails with "module src.config not in
    # sys.modules" because we permanently removed it from the registry.
    _saved_modules = dict(sys.modules)

    try:
        for config_kwargs in [
            {"SSO_MODE": "off", "SSO_DIAGNOSTICS": "true"},
            {"SSO_MODE": "tailscale", "SSO_DIAGNOSTICS": "false"},
        ]:
            for k, v in config_kwargs.items():
                monkeypatch.setenv(k, v)

            # Force re-import of ui_server with new env
            for mod in list(sys.modules.keys()):
                if "ui_server" in mod or "config" in mod or "settings" in mod:
                    del sys.modules[mod]

            monkeypatch.setattr("src.config.SSO_MODE", config_kwargs["SSO_MODE"], raising=False)
            monkeypatch.setattr("src.config.SSO_DIAGNOSTICS", config_kwargs["SSO_DIAGNOSTICS"] == "true", raising=False)

            from src import ui_server  # type: ignore[import]

            app = ui_server.app

            status, _, _ = asyncio.get_event_loop().run_until_complete(_send_http(app, path="/_trustrag/identity"))
            assert status == 404, (
                f"Identity route must return 404 when SSO_MODE={config_kwargs['SSO_MODE']!r} "
                f"and SSO_DIAGNOSTICS={config_kwargs['SSO_DIAGNOSTICS']!r}, got {status}"
            )
    finally:
        # Restore sys.modules to its pre-test state so that subsequent tests
        # (e.g. those calling importlib.reload on src.config) find the module
        # still registered in the cache.
        sys.modules.clear()
        sys.modules.update(_saved_modules)


def test_identity_route_hides_account_state_from_non_allowed_identity(monkeypatch):
    """P8-AC2 / threat 82 / review L1: the identity route checks shape+allow-list first; a non-allowed caller never learns account state."""
    monkeypatch.setenv("SSO_MODE", "tailscale")
    monkeypatch.setenv("SSO_DIAGNOSTICS", "true")
    monkeypatch.setenv("SSO_ALLOWED_LOGIN", "owner@example.com")
    monkeypatch.setenv("SSO_ACCOUNT", "owner")
    monkeypatch.setattr("src.config.SSO_MODE", "tailscale", raising=False)
    monkeypatch.setattr("src.config.SSO_DIAGNOSTICS", True, raising=False)

    app = _make_ui_server_app(monkeypatch)

    # Request from a non-allowed identity
    status, _, body = asyncio.get_event_loop().run_until_complete(
        _send_http(
            app,
            path="/_trustrag/identity",
            headers=[
                (b"tailscale-user-login", b"attacker@evil.example"),
                (b"origin", f"https://{PUBLIC_HOSTNAME}".encode()),
            ],
        )
    )
    assert status == 403, f"Non-allowed identity must get 403 from identity route, got {status}"
    parsed = json.loads(body)
    # The reason must be 'not_allowed' — not 'no_account' or 'disabled' (account state)
    assert parsed.get("reason") == "not_allowed", (
        f"Non-allowed identity got account-state reason {parsed.get('reason')!r} instead of 'not_allowed'"
    )

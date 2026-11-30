"""
P8-AC1: HTTPS only; security headers; Origin enforcement (src.web_security).

The SecurityMiddleware ASGI class does not exist yet. Every test fails at
ImportError / AssertionError — the correct "tests first" failure mode.
"""

import asyncio

import pytest

# ---------------------------------------------------------------------------
# ASGI test helpers
# ---------------------------------------------------------------------------


async def _send_http(app, method: str = "GET", path: str = "/", headers: list[tuple[bytes, bytes]] | None = None):
    """Drive an ASGI app through one HTTP request and return (status, response_headers, body)."""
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


async def _send_websocket(app, path: str = "/ws", headers: list[tuple[bytes, bytes]] | None = None):
    """Drive an ASGI app through a WebSocket upgrade and return the close_code (None = accepted)."""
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


def _get_header(response_headers: list, name: str) -> list[str]:
    name_lower = name.lower().encode()
    return [v.decode() for k, v in response_headers if k.lower() == name_lower]


PUBLIC_HOSTNAME = "mymachine.tail1234.ts.net"


def _make_app(monkeypatch):
    """Build a minimal ASGI app wrapped by SecurityMiddleware."""
    monkeypatch.setattr("src.config.PUBLIC_HOSTNAME", PUBLIC_HOSTNAME, raising=False)

    async def inner(scope, receive, send):
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
        elif scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": 1000})

    from src.web_security import SecurityMiddleware  # type: ignore[import]

    return SecurityMiddleware(inner, public_hostname=PUBLIC_HOSTNAME)


# ---------------------------------------------------------------------------
# P8-AC1 tests
# ---------------------------------------------------------------------------


def test_security_headers_on_every_http_response(monkeypatch):
    """P8-AC1: every HTTP response from SecurityMiddleware carries the configured security headers."""
    app = _make_app(monkeypatch)

    status, headers, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(app, headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())])
    )
    assert status == 200
    # At minimum these headers must be present
    hsts = _get_header(headers, "strict-transport-security")
    assert hsts, "Missing Strict-Transport-Security header"
    xfo = _get_header(headers, "x-frame-options")
    assert xfo, "Missing X-Frame-Options header"
    xcto = _get_header(headers, "x-content-type-options")
    assert xcto, "Missing X-Content-Type-Options header"


def test_hsts_value_is_conservative(monkeypatch):
    """P8-AC1 / threat 68: HSTS has max-age, no includeSubDomains, no preload."""
    app = _make_app(monkeypatch)
    _, headers, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(app, headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())])
    )
    hsts_values = _get_header(headers, "strict-transport-security")
    assert hsts_values, "No HSTS header"
    hsts = hsts_values[0].lower()
    assert "max-age=" in hsts, f"HSTS missing max-age: {hsts!r}"
    assert "includesubdomains" not in hsts, f"HSTS must not have includeSubDomains: {hsts!r}"
    assert "preload" not in hsts, f"HSTS must not have preload: {hsts!r}"
    # max-age must be at least 1 year (31536000 seconds)
    import re

    m = re.search(r"max-age=(\d+)", hsts)
    assert m and int(m.group(1)) >= 31536000, f"HSTS max-age too short: {hsts!r}"


def test_middleware_does_not_duplicate_existing_headers(monkeypatch):
    """P8-AC1: SecurityMiddleware does not add a header that is already in the downstream response."""
    monkeypatch.setattr("src.config.PUBLIC_HOSTNAME", PUBLIC_HOSTNAME, raising=False)

    # An inner app that already sets X-Content-Type-Options
    async def inner_with_header(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"x-content-type-options", b"nosniff")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    from src.web_security import SecurityMiddleware  # type: ignore[import]

    wrapped = SecurityMiddleware(inner_with_header, public_hostname=PUBLIC_HOSTNAME)

    _, headers, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(wrapped, headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())])
    )
    xcto = _get_header(headers, "x-content-type-options")
    assert len(xcto) == 1, f"X-Content-Type-Options duplicated: {xcto}"


def test_cross_origin_http_request_is_refused_with_fixed_403(monkeypatch):
    """P8-AC1 / threat 67: an HTTP request with a cross-origin Origin header gets exactly 403 with a fixed body."""
    app = _make_app(monkeypatch)
    status, _, body = asyncio.get_event_loop().run_until_complete(
        _send_http(app, headers=[(b"origin", b"https://evil.example")])
    )
    assert status == 403
    import json

    try:
        parsed = json.loads(body)
        assert parsed.get("detail") == "Forbidden.", f"Response body not fixed: {parsed!r}"
    except (json.JSONDecodeError, KeyError):
        pytest.fail(f'403 body was not JSON {{"detail":"Forbidden."}}: {body!r}')


def test_cross_origin_websocket_is_closed_before_accept(monkeypatch):
    """P8-AC1 / threat 67: a cross-origin WebSocket is closed before the accept message."""
    app = _make_app(monkeypatch)
    closed_before, code = asyncio.get_event_loop().run_until_complete(
        _send_websocket(app, headers=[(b"origin", b"https://evil.example")])
    )
    assert closed_before, "WebSocket was accepted before being closed for cross-origin request"
    assert code is not None


def test_same_origin_and_origin_less_requests_pass(monkeypatch):
    """P8-AC1: same-origin Origin and no-Origin requests are allowed through."""
    app = _make_app(monkeypatch)

    # Same-origin HTTP
    status, _, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(app, headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())])
    )
    assert status == 200, f"Same-origin HTTP request was refused: {status}"

    # No Origin header (e.g. direct curl)
    status, _, _ = asyncio.get_event_loop().run_until_complete(_send_http(app, headers=[]))
    assert status == 200, f"Origin-less request was refused: {status}"

    # Same-origin WebSocket
    closed_before, _ = asyncio.get_event_loop().run_until_complete(
        _send_websocket(app, headers=[(b"origin", f"https://{PUBLIC_HOSTNAME}".encode())])
    )
    assert not closed_before, "Same-origin WebSocket was refused"


def test_origin_null_suffix_case_port_and_duplicate_origin_refused(monkeypatch):
    """P8-AC1 / threat 67 / review M5: null, suffix, upper-case, trailing dot, :443, two Origins are all refused."""
    app = _make_app(monkeypatch)

    evil_origins: list[tuple[str, bytes]] = [
        ("null origin", b"null"),
        ("suffix attack", f"https://{PUBLIC_HOSTNAME}.evil.example".encode()),
        ("upper-case scheme", f"HTTPS://{PUBLIC_HOSTNAME}".encode()),
        ("trailing dot", f"https://{PUBLIC_HOSTNAME}.".encode()),
        ("explicit :443", f"https://{PUBLIC_HOSTNAME}:443".encode()),
    ]
    for label, origin_value in evil_origins:
        status, _, _ = asyncio.get_event_loop().run_until_complete(_send_http(app, headers=[(b"origin", origin_value)]))
        assert status == 403, f"Expected 403 for {label!r} but got {status}"

    # Two Origin headers (even if the first is correct)
    status, _, _ = asyncio.get_event_loop().run_until_complete(
        _send_http(
            app,
            headers=[
                (b"origin", f"https://{PUBLIC_HOSTNAME}".encode()),
                (b"origin", f"https://{PUBLIC_HOSTNAME}".encode()),
            ],
        )
    )
    assert status == 403, f"Two Origin headers were not refused: got {status}"


def test_middleware_passes_lifespan_and_refuses_unknown_scope_types(monkeypatch):
    """P8-AC1 / review M5: lifespan scope passes through; any other unknown scope type raises or is refused."""
    monkeypatch.setattr("src.config.PUBLIC_HOSTNAME", PUBLIC_HOSTNAME, raising=False)

    received_lifespans: list[str] = []

    async def inner(scope, receive, send):
        if scope["type"] == "lifespan":
            received_lifespans.append("lifespan")
            # Minimal lifespan protocol response
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            msg2 = await receive()
            if msg2["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})

    from src.web_security import SecurityMiddleware  # type: ignore[import]

    wrapped = SecurityMiddleware(inner, public_hostname=PUBLIC_HOSTNAME)

    async def run_lifespan():
        scope = {"type": "lifespan"}
        events = [
            {"type": "lifespan.startup"},
            {"type": "lifespan.shutdown"},
        ]
        idx = 0

        async def receive():
            nonlocal idx
            e = events[idx]
            idx += 1
            return e

        async def send(msg):
            pass

        await wrapped(scope, receive, send)

    asyncio.get_event_loop().run_until_complete(run_lifespan())
    assert received_lifespans == ["lifespan"], "Lifespan scope was not passed through"

    # Unknown scope type should raise or be refused
    async def run_unknown():
        scope = {"type": "ftp"}  # unknown

        async def receive():
            return {}

        async def send(msg):
            pass

        await wrapped(scope, receive, send)

    with pytest.raises(ValueError):
        asyncio.get_event_loop().run_until_complete(run_unknown())


def test_refusal_never_echoes_origin_or_host(monkeypatch):
    """P8-AC1 / review M5: 403 response body never includes the Origin or Host value."""
    app = _make_app(monkeypatch)

    evil_origin = b"https://evil-and-secret-hostname.example"
    evil_host = b"evil-and-secret-hostname.example"

    status, response_headers, body = asyncio.get_event_loop().run_until_complete(
        _send_http(
            app,
            headers=[
                (b"origin", evil_origin),
                (b"host", evil_host),
            ],
        )
    )
    assert status == 403
    # The body must not echo the origin or host
    body_str = body.decode("utf-8", errors="replace")
    assert evil_origin.decode() not in body_str, f"403 body echoes the Origin header: {body_str!r}"
    assert evil_host.decode() not in body_str, f"403 body echoes the Host header: {body_str!r}"
    # Header values also must not echo
    for _, v in response_headers:
        v_str = v.decode("utf-8", errors="replace")
        assert evil_origin.decode() not in v_str

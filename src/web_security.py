"""
ASGI security middleware for the cloud UI server (P8-AC1, ADR 0017).

Why this module: Streamlit does not set all required security headers, and its own CORS check allows
same-origin and missing Origins but not the strict byte-exact check that guards against ambient-authority
cross-site requests.  This pure ASGI class wraps the st.App and runs BEFORE Streamlit sees any request.

Security contract (plan 2.4, section 2.5):
- Adds `config.SECURITY_HEADERS` to every `http.response.start` without overriding a header Streamlit
  already set (e.g. `X-Content-Type-Options`).
- Refuses an `Origin` that is not byte-for-byte `https://<PUBLIC_HOSTNAME>`:
  - no case folding (`HTTPS://...` refused)
  - no trailing dot (`https://name.ts.net.` refused)
  - no explicit port (`https://name.ts.net:443` refused)
  - `null` refused
  - more than one `Origin` header refused (review M5)
  - WebSocket: `websocket.close` BEFORE `websocket.accept`
  - HTTP: 403 `{"detail":"Forbidden."}` (fixed body, never echoes Origin or Host, review M5)
- Passes `lifespan` scopes through to the inner app untouched.
- Raises for any unknown scope type.
"""

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any


class SecurityMiddleware:
    """Pure ASGI middleware: security headers + strict Origin check."""

    def __init__(self, app: Any, *, public_hostname: str = "") -> None:
        self._app = app
        self._public_hostname = public_hostname

    # ---------------------------------------------------------------------- ASGI entrypoint

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        scope_type = scope.get("type", "")
        if scope_type == "lifespan":
            # Pass lifespan events through without modification.
            await self._app(scope, receive, send)
            return

        if scope_type == "http":
            await self._handle_http(scope, receive, send)
            return

        if scope_type == "websocket":
            await self._handle_websocket(scope, receive, send)
            return

        # Unknown scope type: refuse (review M5 — plan says "refuses any other unknown scope type").
        raise ValueError(f"SecurityMiddleware: unknown scope type {scope_type!r}")

    # ---------------------------------------------------------------------- helpers

    def _resolve_hostname(self) -> str:
        """Return the configured hostname, checking config at call time for testability."""
        if self._public_hostname:
            return self._public_hostname
        from src import config  # read at call time so tests can monkeypatch

        return config.PUBLIC_HOSTNAME

    def _get_origin_values(self, headers: list[tuple[bytes, bytes]]) -> list[bytes]:
        """All `origin` header values (case-insensitive match on name)."""
        return [v for k, v in headers if k.lower() == b"origin"]

    def _origin_allowed(self, origins: list[bytes]) -> bool:
        """True when there is exactly one Origin and it is byte-for-byte `https://<PUBLIC_HOSTNAME>`."""
        if len(origins) != 1:
            return False
        hostname = self._resolve_hostname()
        expected = f"https://{hostname}".encode()
        return origins[0] == expected

    def _security_headers_to_add(self, existing_names: set[bytes]) -> list[tuple[bytes, bytes]]:
        """Security headers not already present in the downstream response."""
        from src import config  # read at call time

        result: list[tuple[bytes, bytes]] = []
        for name, value in config.SECURITY_HEADERS:
            if name.lower().encode() not in existing_names:
                result.append((name.encode(), value.encode()))
        return result

    # ---------------------------------------------------------------------- HTTP

    async def _handle_http(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
        origins = self._get_origin_values(headers)

        if origins and not self._origin_allowed(origins):
            # Refuse with 403 — fixed body, never echoes Origin or Host (review M5).
            body = json.dumps({"detail": "Forbidden."}).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        # Pass to the inner app, intercepting `http.response.start` to inject security headers.
        async def _send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                existing = list(message.get("headers", []))
                existing_names = {k.lower() for k, _ in existing}
                extra = self._security_headers_to_add(existing_names)
                message = {**message, "headers": existing + extra}
            await send(message)

        await self._app(scope, receive, _send_with_headers)

    # ---------------------------------------------------------------------- WebSocket

    async def _handle_websocket(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
        origins = self._get_origin_values(headers)

        if origins and not self._origin_allowed(origins):
            # Close BEFORE accept (plan 2.5, threat 67).
            await send({"type": "websocket.close", "code": 1008})
            return

        await self._app(scope, receive, send)

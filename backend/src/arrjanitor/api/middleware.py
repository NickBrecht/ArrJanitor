"""ASGI middleware: Host-header allow-list (DNS rebinding, SPEC 8.6) and browser security headers (SPEC 8.7).

One CSP for every path, the API docs page included (it is self-hosted, script-free HTML).
"""

from __future__ import annotations

import ipaddress
import json
import logging
from typing import Any

log = logging.getLogger("arrjanitor.security")

CSP = (
    "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; "
    "form-action 'self'"
)
STATIC_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
]
_MANAGED = {b"content-security-policy", b"server"} | {k for k, _ in STATIC_HEADERS}
_MAX_LOGGED_HOSTS = 64


def host_name(value: str) -> str:
    """Host header value -> lowercase host without port or trailing dot; IPv6 literals without brackets."""
    v = value.strip().lower()
    if v.startswith("["):
        return v[1 : v.find("]")] if "]" in v else ""
    if v.count(":") == 1:
        v = v.split(":", 1)[0]
    return v.rstrip(".")


def host_allowed(name: str, allowed: frozenset[str] | None) -> bool:
    if allowed is None:
        return True
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name == "localhost" or name in allowed:
        return True
    return any(a.startswith("*.") and name.endswith(a[1:]) for a in allowed)


class SecurityMiddleware:
    def __init__(self, app: Any, allowed_hosts: frozenset[str] | None) -> None:
        self.app, self.allowed = app, allowed_hosts
        self._logged: set[str] = set()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        raw = next((v for k, v in scope.get("headers", ()) if k == b"host"), b"")
        name = host_name(raw.decode("latin-1"))
        if not host_allowed(name, self.allowed):
            self._log_rejected(name)
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await _reject(send, _wants_html(scope))
            return
        csp = CSP.encode()

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in _MANAGED]
                headers += [*STATIC_HEADERS, (b"content-security-policy", csp)]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def _log_rejected(self, name: str) -> None:
        if name in self._logged or len(self._logged) >= _MAX_LOGGED_HOSTS:
            return
        self._logged.add(name)
        log.warning(
            "rejected request with Host %r; add it to ARRJANITOR_ALLOWED_HOSTS if you reach ArrJanitor by this name",
            name[:100],
        )


_REJECT_HTML = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ArrJanitor: host name not allowed</title></head>
<body><h1>Host name not allowed</h1>
<p>ArrJanitor refused the host name you used. Open it by IP address or add this name to
ARRJANITOR_ALLOWED_HOSTS and restart the container.</p></body></html>
"""
_REJECT_JSON = json.dumps(
    {
        "error": {
            "code": "invalid_host",
            "message": "Host header not allowed; set ARRJANITOR_ALLOWED_HOSTS to the name you use",
            "details": None,
        }
    }
).encode()


def _wants_html(scope: dict) -> bool:
    accept = next((v for k, v in scope.get("headers", ()) if k == b"accept"), b"").lower()
    return b"text/html" in accept


async def _reject(send: Any, html: bool) -> None:
    body, ctype = (_REJECT_HTML, b"text/html; charset=utf-8") if html else (_REJECT_JSON, b"application/json")
    await send(
        {
            "type": "http.response.start",
            "status": 400,
            "headers": [
                (b"content-type", ctype),
                (b"content-length", str(len(body)).encode()),
                *STATIC_HEADERS,
                (b"content-security-policy", CSP.encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})

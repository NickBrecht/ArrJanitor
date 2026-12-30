"""Actionable ``test_connection`` messages.

HTTP-level failures are tagged with a ``reason`` in http.py; ``explain`` turns (app, reason) into what to check,
with the app's usual port and where its setting lives. Messages name the URL only through ``safe_url`` (no
query string, no userinfo) and never contain keys, passwords, tokens or cookies.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from arrjanitor.contracts.errors import IntegrationError

from .http import reason_of

PORTS = {
    "Sonarr": 8989,
    "Radarr": 7878,
    "Deluge": 8112,
    "qBittorrent": 8080,
    "Transmission": 9091,
    "Plex": 32400,
    "Prowlarr": 9696,
}

CREDENTIALS = {
    "Sonarr": "API key rejected: copy it from Sonarr > Settings > General > Security > API Key",
    "Radarr": "API key rejected: copy it from Radarr > Settings > General > Security > API Key",
    "Prowlarr": "API key rejected: copy it from Prowlarr > Settings > General > Security > API Key",
    "Deluge": "password rejected: use the Deluge Web UI password (Preferences > Interface)",
    "qBittorrent": "username or password rejected (qBittorrent > Tools > Options > Web UI > Authentication)",
    "Transmission": "username or password rejected (rpc-username / rpc-password in Transmission's settings.json)",
    "Plex": "Plex token rejected: get a current X-Plex-Token from Plex Web (an item > Get Info > View XML)",
}

WRONG_PLACE = {
    "Sonarr": "no Sonarr API at this URL. Check the port (usually 8989) and, if Sonarr has a URL base "
    "(Settings > General > URL Base, e.g. /sonarr), include it "
    "(http://host:8989/sonarr); leave it out if Sonarr has none",
    "Radarr": "no Radarr API at this URL. Check the port (usually 7878) and, if Radarr has a URL base "
    "(Settings > General > URL Base, e.g. /radarr), include it "
    "(http://host:7878/radarr); leave it out if Radarr has none",
    "Prowlarr": "no Prowlarr API at this URL. Check the port (usually 9696) and, if Prowlarr has a URL base "
    "(Settings > General > URL Base, e.g. /prowlarr), include it",
    "Deluge": "no Deluge Web UI at this URL. Use the Web UI address (usually port 8112, plus its URL base behind a "
    "proxy); the daemon port 58846 does not work",
    "qBittorrent": "no qBittorrent Web API at this URL. Use the Web UI address (usually port 8080, plus its path "
    "behind a reverse proxy)",
    "Transmission": "no Transmission RPC at this URL. Use the web interface address (usually port 9091); "
    "ArrJanitor adds /transmission/rpc itself",
    "Plex": "no Plex Media Server at this URL. Use the server address, usually http://host:32400",
}


def explain(app: str, exc: IntegrationError, *, base_url: str = "", timeout_s: float | None = None) -> str:
    """One actionable sentence for a failed connection test (falls back to the error's own message).
    ``base_url`` is the client's parsed base URL (no userinfo/query)."""
    reason = reason_of(exc)
    detail = str(exc)
    service = exc.service or app
    parts = urlsplit(base_url) if base_url else None
    url_host = parts.hostname if parts else None
    where = f"{parts.scheme}://{parts.netloc}" if parts and parts.netloc else "this URL"
    if reason in ("http_401", "http_403") and app in CREDENTIALS:
        if app == "Transmission" and reason == "http_403":
            return (
                f"{service}: Transmission refused this address: add ArrJanitor's IP to rpc-whitelist "
                f"or turn off rpc-whitelist-enabled in settings.json{_code(reason)}"
            )
        return f"{service}: {CREDENTIALS[app]}{_code(reason)}"
    if reason in ("html", "http_404", "redirect", "bad_json", "not_http") and app in WRONG_PLACE:
        extra = " (it redirected: an auth proxy in front, or http vs https?)" if reason == "redirect" else ""
        return f"{service}: {WRONG_PLACE[app]}{extra}{_code(reason)}"
    if reason == "refused":
        hint = ""
        if url_host in ("localhost", "127.0.0.1", "::1"):
            hint = (
                " Inside Docker, localhost is ArrJanitor's own container: use the host's LAN IP or the container name."
            )
        return (
            f"{service}: cannot connect ({where}): is {app} running, and are the host and port right "
            f"(usually {PORTS.get(app, '?')})?{hint}{_code(reason)}"
        )
    if reason == "dns":
        return f"{service}: host name not found ({where}): check the spelling, or use an IP address{_code(reason)}"
    if reason == "timeout":
        secs = f" within {timeout_s:g} s" if timeout_s else ""
        return (
            f"{service}: {app} did not answer{secs}: overloaded or behind a firewall? Raise the timeout{_code(reason)}"
        )
    if reason == "tls":
        return f"{service}: TLS certificate not trusted: fix it, use http://, or turn off 'Verify TLS'{_code(reason)}"
    if reason == "unavailable":
        return f"{service}: {app} (or a proxy in front of it) is unavailable: try again later{_code(reason)}"
    if reason == "invalid_url":
        return f"{service}: the URL is not valid: use http://host:port"
    return detail


CODES = {
    "http_401": "HTTP 401",
    "http_403": "HTTP 403",
    "http_404": "HTTP 404",
    "redirect": "HTTP redirect",
    "html": "got an HTML page",
    "bad_json": "not the expected API response",
    "not_http": "not an HTTP server",
    "refused": "connection refused",
    "dns": "DNS lookup failed",
    "timeout": "timeout",
    "tls": "TLS error",
    "unavailable": "HTTP 502/503/504",
}


def _code(reason: str | None) -> str:
    return f" [{CODES[reason]}]" if reason in CODES else ""

"""Shared HTTP plumbing for every integration: URL handling, retries with backoff, error translation.

Nothing here logs or raises with secrets: messages carry the service label, the HTTP method, a sanitized
URL (scheme://host[:port]/path, no userinfo, no query) and a status code or exception class name.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

from arrjanitor.contracts.errors import (
    AuthenticationError,
    IntegrationError,
    ProtocolError,
    ServiceUnreachableError,
)

log = logging.getLogger("arrjanitor.integrations")

USER_AGENT = "ArrJanitor/2"

#: Status codes that mean "the service (or the proxy in front of it) is temporarily unavailable".
UNAVAILABLE_STATUSES = frozenset({502, 503, 504})
#: Status codes worth retrying for idempotent requests.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """attempts = total tries (1 = no retry). Delay before try n (n>=2): base * factor**(n-2), +-jitter, capped."""

    attempts: int = 3
    base_delay_s: float = 0.5
    factor: float = 2.0
    max_delay_s: float = 10.0
    jitter: float = 0.2

    def delay(self, retry_number: int, retry_after: float | None = None) -> float:
        d = min(self.max_delay_s, self.base_delay_s * self.factor ** (retry_number - 1))
        if retry_after is not None:
            d = min(self.max_delay_s, max(d, retry_after))
        if self.jitter:
            d *= 1 + random.uniform(-self.jitter, self.jitter)  # noqa: S311 - not crypto
        return max(0.0, d)


NO_RETRY = RetryPolicy(attempts=1)


@dataclass(frozen=True, slots=True)
class BaseUrl:
    """A configured service URL split into a credential-free base and optional userinfo credentials."""

    base: str  # scheme://host[:port][/prefix] without trailing slash, no userinfo/query/fragment
    username: str | None
    password: str | None

    @property
    def display(self) -> str:
        return self.base


def parse_base_url(url: str, *, strip_suffixes: Iterable[str] = ()) -> BaseUrl:
    """Validate and normalise a user-entered base URL.

    - only http/https, a host is required;
    - userinfo ("http://user:pass@host") is removed from the URL and returned separately;
    - query and fragment are dropped; trailing slashes removed;
    - any of ``strip_suffixes`` (e.g. "/api/v3") at the end of the path is removed, so users may paste
      either the UI URL or the API URL.
    Raises ProtocolError (without echoing the URL, which may contain credentials).
    """
    raw = (url or "").strip()
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port  # validates the port
    except ValueError as exc:
        raise ProtocolError("invalid URL") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise ProtocolError("URL must start with http:// or https://")
    if not parts.hostname:
        raise ProtocolError("URL has no host")
    path = parts.path.rstrip("/")
    changed = True
    while changed:
        changed = False
        for suffix in strip_suffixes:
            if suffix and path.lower().endswith(suffix.lower()):
                path = path[: -len(suffix)].rstrip("/")
                changed = True
    host = parts.hostname
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    base = urlunsplit((parts.scheme.lower(), netloc, path, "", ""))
    username = unquote(parts.username) if parts.username else None
    password = unquote(parts.password) if parts.password else None
    return BaseUrl(base=base, username=username, password=password)


def safe_url(url: httpx.URL | str) -> str:
    """scheme://host[:port]/path, never userinfo or query string."""
    u = httpx.URL(str(url))
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme}://{u.host}{port}{u.path}"


def build_timeout(timeout_s: float) -> httpx.Timeout:
    timeout_s = max(0.1, float(timeout_s))
    return httpx.Timeout(timeout_s, connect=min(timeout_s, 10.0))


class HttpSession:
    """Thin wrapper around httpx.Client that owns retries and error translation.

    ``request`` returns the httpx.Response for any status (callers decide what a 401/403/409 means) but
    raises ServiceUnreachableError for transport failures and 502/503/504 after retries.
    """

    def __init__(
        self,
        *,
        service: str,
        base: BaseUrl,
        timeout_s: float,
        verify_tls: bool,
        headers: dict[str, str] | None = None,
        auth: httpx.Auth | tuple[str, str] | None = None,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.service = service
        self.base = base
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        all_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        all_headers.update(headers or {})
        self.client = httpx.Client(
            base_url=base.base,
            timeout=build_timeout(timeout_s),
            verify=verify_tls,
            headers=all_headers,
            auth=auth,
            follow_redirects=False,
            transport=transport,
            trust_env=False,  # never pick up proxies / netrc credentials from the environment
        )

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------------------------------------------- core
    def request(
        self,
        method: str,
        path: str,
        *,
        idempotent: bool,
        retry: RetryPolicy | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send one request with retries.

        idempotent=True: retry transport errors, timeouts and RETRY_STATUSES.
        idempotent=False (mutations): retry only when the request certainly never reached the server
        (connection refused / connect timeout), so a remove is never sent twice blindly.
        """
        policy = retry or self.retry
        attempts = max(1, policy.attempts)
        last_exc: Exception | None = None
        resp: httpx.Response | None = None
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                ra = _retry_after(resp) if resp is not None else None
                self._sleep(policy.delay(attempt - 1, ra))
            resp = None
            started = time.monotonic()
            try:
                resp = self.client.request(method, path, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
                log.debug(
                    "%s: %s %s failed: %s (try %d/%d)",
                    self.service,
                    method,
                    path,
                    type(exc).__name__,
                    attempt,
                    attempts,
                )
                continue  # never reached the server: safe to retry even for mutations
            except httpx.TimeoutException as exc:
                last_exc = exc
                log.debug("%s: %s %s timed out (try %d/%d)", self.service, method, path, attempt, attempts)
                if idempotent:
                    continue
                break
            except (httpx.TransportError, httpx.InvalidURL, httpx.UnsupportedProtocol) as exc:
                last_exc = exc
                log.debug(
                    "%s: %s %s transport error %s (try %d/%d)",
                    self.service,
                    method,
                    path,
                    type(exc).__name__,
                    attempt,
                    attempts,
                )
                if idempotent and isinstance(exc, httpx.TransportError):
                    continue
                break
            log.debug(
                "%s: %s %s -> %d (%.0f ms)",
                self.service,
                method,
                safe_url(resp.request.url),
                resp.status_code,
                (time.monotonic() - started) * 1000,
            )
            if idempotent and resp.status_code in RETRY_STATUSES and attempt < attempts:
                continue
            break
        if resp is None:
            raise self._transport_error(method, path, last_exc)
        if resp.status_code in UNAVAILABLE_STATUSES:
            raise tag(
                ServiceUnreachableError(
                    f"{self.service}: HTTP {resp.status_code} from {self._where(path)} (service or proxy unavailable)",
                    service=self.service,
                ),
                "unavailable",
            )
        return resp

    def _where(self, path: str) -> str:
        return safe_url(self.base.base.rstrip("/") + "/" + path.lstrip("/"))

    def _transport_error(self, method: str, path: str, exc: Exception | None) -> IntegrationError:
        where = self._where(path)
        reason = "connect_failed"
        if isinstance(exc, httpx.TimeoutException):
            msg, reason = f"{self.service}: timed out talking to {where}", "timeout"
        elif isinstance(exc, httpx.ConnectError):
            text = str(exc).lower()
            if "ssl" in text or "certificate" in text or "tls" in text:
                msg = f"{self.service}: TLS error connecting to {where} (certificate not trusted? see 'verify TLS')"
                reason = "tls"
            elif "name or service" in text or "nodename" in text or "getaddrinfo" in text:
                msg, reason = f"{self.service}: host name not found for {where}", "dns"
            else:
                msg = f"{self.service}: cannot connect to {where} (connection refused or host unreachable)"
                reason = "refused"
        elif isinstance(exc, httpx.UnsupportedProtocol | httpx.InvalidURL):
            return tag(ProtocolError(f"{self.service}: invalid URL", service=self.service), "invalid_url")
        else:
            # e.g. RemoteProtocolError: something answered, but not with HTTP (a raw daemon port)
            name = type(exc).__name__ if exc else "unknown error"
            msg, reason = f"{self.service}: connection to {where} failed ({name})", "not_http"
        return tag(ServiceUnreachableError(msg, service=self.service), reason)

    # ------------------------------------------------------------------------------------------- helpers
    def expect_json(self, resp: httpx.Response) -> Any:
        """Parse a 2xx JSON body or raise ProtocolError. 401/403 -> AuthenticationError."""
        self.raise_for_status(resp)
        try:
            return resp.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            ctype = resp.headers.get("content-type", "")
            hint = " (got HTML: wrong URL base or a login page in front of it?)" if "html" in ctype else ""
            raise tag(
                ProtocolError(
                    f"{self.service}: invalid JSON from {safe_url(resp.request.url)}{hint}", service=self.service
                ),
                "html" if "html" in ctype else "bad_json",
            ) from exc

    def raise_for_status(self, resp: httpx.Response) -> None:
        code = resp.status_code
        where = safe_url(resp.request.url)
        if 200 <= code < 300:
            return
        if code in (401, 403):
            raise tag(
                AuthenticationError(
                    f"{self.service}: HTTP {code} from {where} (check credentials)", service=self.service
                ),
                f"http_{code}",
            )
        if 300 <= code < 400:
            raise tag(
                ProtocolError(
                    f"{self.service}: HTTP {code} redirect from {where} (wrong URL base, or an auth proxy in front?)",
                    service=self.service,
                ),
                "redirect",
            )
        if code == 404:
            raise tag(
                ProtocolError(f"{self.service}: HTTP 404 from {where} (wrong URL or URL base?)", service=self.service),
                "http_404",
            )
        raise tag(ProtocolError(f"{self.service}: HTTP {code} from {where}", service=self.service), "http_other")


def tag[E: IntegrationError](exc: E, reason: str) -> E:
    """Attach a machine-readable ``reason`` (see diagnose.py) to an error; the message stays as it is."""
    exc.reason = reason  # type: ignore[attr-defined]
    return exc


def reason_of(exc: BaseException) -> str | None:
    return getattr(exc, "reason", None)


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None

"""Validation of instance / download-client URLs (SSRF and secret-exfiltration guards).

ArrJanitor must reach LAN services, so private and loopback addresses are allowed. What is refused:
- schemes other than http/https, credentials in the URL, query strings and fragments;
- link-local, multicast, unspecified and broadcast addresses (cloud metadata lives at 169.254.169.254 /
  fd00:ec2::254), literal or resolved at use time (``check_target``);
- known metadata host names.
Changing a URL's origin requires re-entering the secret (routes enforce it with ``same_origin``), so a
stolen session cannot redirect a stored API key/password to another host.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

BLOCKED_HOSTNAMES = {"metadata.google.internal", "metadata", "instance-data", "instance-data.ec2.internal"}
_METADATA_V6 = ipaddress.ip_address("fd00:ec2::254")


class UrlError(ValueError):
    pass


def _blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip == _METADATA_V6
        or (isinstance(ip, ipaddress.IPv4Address) and ip == ipaddress.IPv4Address("255.255.255.255"))
    )


def normalize_service_url(url: str) -> str:
    """Validate and return the canonical form (no trailing slash). Raises UrlError with a safe message."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        port = parts.port  # raises ValueError on a bad port
    except ValueError as exc:
        raise UrlError("URL is not valid") from exc
    if parts.scheme not in ("http", "https"):
        raise UrlError("URL must start with http:// or https://")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UrlError("URL must not contain credentials; use the API key / username / password fields")
    if parts.query or parts.fragment:
        raise UrlError("URL must not contain a query string or fragment")
    host = (parts.hostname or "").lower()
    if not host:
        raise UrlError("URL has no host")
    if host in BLOCKED_HOSTNAMES:
        raise UrlError("this host is not allowed")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None  # a name: checked at use time (check_target)
    if literal is not None and _blocked_ip(literal):
        raise UrlError("link-local, multicast and unspecified addresses are not allowed")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    default = 443 if parts.scheme == "https" else 80
    return parts.scheme, (parts.hostname or "").lower(), parts.port or default


def same_origin(a: str, b: str) -> bool:
    return origin(a) == origin(b)


def check_target(url: str) -> None:
    """Resolve the host and refuse blocked addresses. Unresolvable names pass (the client will fail)."""
    host = origin(url)[1]
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            continue
        if _blocked_ip(ip):
            raise UrlError("host resolves to a blocked address (link-local/metadata)")

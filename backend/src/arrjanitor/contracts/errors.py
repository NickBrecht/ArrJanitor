"""Exceptions raised by Integrations (arr clients and download-client adapters).

Adapters must translate every transport/HTTP/JSON problem into one of these. Messages must never contain
secrets (API keys, passwords, tracker passkeys, cookies).
"""


class IntegrationError(Exception):
    """Base class. ``service`` is a human label such as "Sonarr 'tv'"."""

    def __init__(self, message: str, *, service: str | None = None) -> None:
        super().__init__(message)
        self.service = service


class ServiceUnreachableError(IntegrationError):
    """DNS failure, connection refused, timeout, TLS error."""


class AuthenticationError(IntegrationError):
    """401/403, wrong API key, wrong password, Deluge auth.login returned false."""


class ProtocolError(IntegrationError):
    """Unexpected status code or response shape, unsupported version (e.g. Deluge 1.3)."""


class TorrentNotFoundError(IntegrationError):
    """The hash is not (or no longer) in the client. Executor treats this as 'gone', not a failure."""

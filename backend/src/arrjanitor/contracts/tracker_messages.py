"""Tracker messages (SPEC 5.7): the one place that makes a raw tracker message safe to keep.

Raw messages can contain announce URLs, passkeys, user names in URLs and the owner's IP address. Adapters call
``sanitize_tracker_message`` before the text leaves them: a raw message is never stored, logged, raised or returned.
Both functions are idempotent and never raise.
"""

from __future__ import annotations

import re
import unicodedata

MAX_MESSAGE_LENGTH = 300

_URL = re.compile(r"\b(?:[a-z][a-z0-9+.-]*://|www\.)\S+", re.IGNORECASE)
# host.tld/path without a scheme: the path may hold a passkey
_BARE_URL = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/\S*", re.IGNORECASE)
_SECRET_PARAM = re.compile(
    r"\b(pass_?key|auth_?key|torrent_?pass|api_?key|token|secret|pid|uid|uk)\b(\s*[=:]\s*)(?!<)[^\s&,;]+", re.IGNORECASE
)
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{0,4}:){3,7}[0-9a-f]{0,4}(?![\w:])", re.IGNORECASE)
_LONG_HEX = re.compile(r"(?<![0-9a-z])[0-9a-f]{16,}(?![0-9a-z])", re.IGNORECASE)
# other long tokens that mix letters and digits (base32/base64 keys); release names contain separators
_LONG_TOKEN = re.compile(
    r"(?<![0-9a-z])(?=[a-z+/_-]*\d)(?=[\d+/_-]*[a-z])[0-9a-z+/_-]{20,}={0,2}(?![0-9a-z])", re.IGNORECASE
)
_DIGITS = re.compile(r"\d+")
_SPACE = re.compile(r"\s+")


def sanitize_tracker_message(raw: object) -> str:
    """Display text: URLs, addresses, key parameters and long tokens replaced by ``<url>``, ``<ip>`` and ``<id>``,
    whitespace collapsed, control characters dropped, at most ``MAX_MESSAGE_LENGTH`` characters. "" when blank."""
    if not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", raw)
    text = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in text)
    text = _URL.sub("<url>", text)
    text = _BARE_URL.sub("<url>", text)
    text = _SECRET_PARAM.sub(r"\1\2<id>", text)
    text = _IPV4.sub("<ip>", text)
    text = _IPV6.sub("<ip>", text)
    text = _LONG_HEX.sub("<id>", text)
    text = _LONG_TOKEN.sub("<id>", text)
    return _SPACE.sub(" ", text).strip()[:MAX_MESSAGE_LENGTH].strip()


def tracker_message_key(message: str) -> str:
    """Comparison form of a message: sanitised, case-folded, every run of digits as ``#``, no trailing punctuation.
    Classification and the owner's marks compare this form only."""
    return _DIGITS.sub("#", sanitize_tracker_message(message).casefold()).strip(" .!")


__all__ = ["MAX_MESSAGE_LENGTH", "sanitize_tracker_message", "tracker_message_key"]

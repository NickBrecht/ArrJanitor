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
# user:password@host without a scheme, and mail addresses
_USERINFO = re.compile(r"[^\s<>\"'(),;]+@[a-z0-9\[][^\s<>\"'(),;]*", re.IGNORECASE)
# host.tld/path without a scheme: the path may hold a passkey
_BARE_URL = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/\S*", re.IGNORECASE)
# name=value or name: value, whatever the value looks like; any name that ends in "key"
_SECRET_PARAM = re.compile(
    r"\b(\w*key|torrent_?pass|\w*token|secret|password|auth|hash|info_?hash|sid|session(?:_?id)?|pid|uid|uk)\b"
    r"(\s*[=:]\s*)(?!<)[^\s&,;]+",
    re.IGNORECASE,
)
# "passkey abc123": the word after a key name, unless it is an ordinary word of such a message. Losing a word is fine,
# keeping a key is not.
_KEY_WORDS = (
    "a also an and are authentication banned been but by cannot check contact could did disabled does error expired "
    "failed failure for format found from has have in incorrect invalid is length mismatch missing must no not of on "
    "or please provided rejected required reset specified supplied that the this to unknown was wrong you your"
)
_SECRET_WORD = re.compile(
    r"\b(pass ?key|auth ?key|rss ?key|torrent[ _]pass|api ?key|user ?key)(\s+)(?!<)"
    rf"(?!(?:{'|'.join(_KEY_WORDS.split())})\b)[^\s&,;]+",
    re.IGNORECASE,
)
_SECRET_DIGIT_WORD = re.compile(
    r"\b(key|password|token|sid|session|hash|info_?hash)(\s+)(?!<)(?=\S*\d)[^\s&,;]+", re.IGNORECASE
)
# percent-encoded binary (an info-hash in a URL): at least four %XX in one word
_PERCENT = re.compile(r"[^\s%]*(?:%[0-9a-f]{2}[^\s%]*){4,}", re.IGNORECASE)
_LONG_LETTERS = re.compile(r"(?<![0-9a-z])[a-z]{20,}(?![0-9a-z])", re.IGNORECASE)  # no word of a real message is longer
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
    text = _USERINFO.sub("<url>", text)
    text = _BARE_URL.sub("<url>", text)
    text = _PERCENT.sub("<id>", text)
    text = _SECRET_PARAM.sub(r"\1\2<id>", text)
    text = _SECRET_WORD.sub(r"\1\2<id>", text)
    text = _SECRET_DIGIT_WORD.sub(r"\1\2<id>", text)
    text = _IPV4.sub("<ip>", text)
    text = _IPV6.sub("<ip>", text)
    text = _LONG_HEX.sub("<id>", text)
    text = _LONG_TOKEN.sub("<id>", text)
    text = _LONG_LETTERS.sub("<id>", text)
    return _SPACE.sub(" ", text).strip()[:MAX_MESSAGE_LENGTH].strip()


def tracker_message_key(message: str) -> str:
    """Comparison form of a message: sanitised, case-folded, every run of digits as ``#``, no trailing punctuation.
    Classification and the owner's marks compare this form only."""
    return _DIGITS.sub("#", sanitize_tracker_message(message).casefold()).strip(" .!")


__all__ = ["MAX_MESSAGE_LENGTH", "sanitize_tracker_message", "tracker_message_key"]

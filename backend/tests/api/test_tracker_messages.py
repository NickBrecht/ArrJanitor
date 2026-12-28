"""SPEC 5.7 U1: nothing secret survives sanitising, and the wording needed to classify a message does."""

from __future__ import annotations

import pytest

from arrjanitor.contracts.tracker_messages import (
    MAX_MESSAGE_LENGTH,
    sanitize_tracker_message,
    tracker_message_key,
)

KEY = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Unregistered torrent", "Unregistered torrent"),
        ("torrent not registered with this tracker", "torrent not registered with this tracker"),
        ("This torrent does not exist", "This torrent does not exist"),
        ("Unregistered torrent: Dupe: Some.Release.2019.1080p", "Unregistered torrent: Dupe: Some.Release.2019.1080p"),
        ("Other: repacked with more subtitles", "Other: repacked with more subtitles"),
        ("skipping tracker announce (unreachable)", "skipping tracker announce (unreachable)"),
        (
            f"Trumped: Internal available: https://t.example.org/t?id=5&passkey={KEY}",
            "Trumped: Internal available: <url>",
        ),
        (f"Complete Season Uploaded: www.example.org/{KEY}/x", "Complete Season Uploaded: <url>"),
        (f"see tracker.example.org/{KEY}/announce now", "see <url> now"),
        (f"bad key {KEY}", "bad key <id>"),
        ("invalid passkey=abc123", "invalid passkey=<id>"),
        ("Your IP 203.0.113.7:51413 is banned", "Your IP <ip> is banned"),
        ("Your IP 2001:db8:0:0:0:0:0:7 is banned", "Your IP <ip> is banned"),
        ("key MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U rejected", "key <id> rejected"),
        ("unknown info_hash %01%23Eg%89%ab%cd%ef%01%23Eg", "unknown info_hash <id>"),
        ("bad hash x%01%23%45%67%89y here", "bad hash <id> here"),
        ("for owner_name:hunter2pw@t.example.net/x now", "for <url> now"),
        ("mail staff@example.org, thanks", "mail <url>, thanks"),
        ("wrong password hunter2", "wrong password <id>"),
        ("bad key=abc123xyz", "bad key=<id>"),
        ("rsskey=abc123", "rsskey=<id>"),
        ("sid=9f8e7d expired", "sid=<id> expired"),
        ("Token: abcdef", "Token: <id>"),
        ("invalid passkey abc123", "invalid passkey <id>"),
        ("invalid passkey abcdef", "invalid passkey <id>"),
        ("Unregistered torrent pass Zz9", "Unregistered torrent pass <id>"),
        ("bad key abc123", "bad key <id>"),
        ("wrong abcdefghijklmnopqrstuvwxyzabcdef given", "wrong <id> given"),
        # ordinary wordings around the same names stay readable
        ("Passkey not found", "Passkey not found"),
        ("Your passkey is invalid", "Your passkey is invalid"),
        ("Unregistered torrent pass", "Unregistered torrent pass"),
        (
            "Trumped: superior source, see comps: https://t.example.net/c/9",
            "Trumped: superior source, see comps: <url>",
        ),
        ("Unregistered torrent: Dupe: The Key 2019", "Unregistered torrent: Dupe: The Key <id>"),  # lost, not leaked
        ("  two\n\tlines\x00 ", "two lines"),
        ("", ""),
        (None, ""),
        (7, ""),
    ],
)
def test_sanitize(raw: object, clean: str) -> None:
    out = sanitize_tracker_message(raw)
    assert out == clean
    assert sanitize_tracker_message(out) == out  # idempotent
    assert KEY not in out


def test_sanitize_is_bounded() -> None:
    assert len(sanitize_tracker_message("word " * 500)) <= MAX_MESSAGE_LENGTH


def test_a_secret_cut_by_the_length_limit_does_not_survive() -> None:
    raw = "x " * (MAX_MESSAGE_LENGTH // 2 - 4) + KEY
    assert KEY[:8] not in sanitize_tracker_message(raw)


def test_key_masks_digits_and_case() -> None:
    assert tracker_message_key("Retry in 120 seconds.") == tracker_message_key("retry in 7 seconds")
    assert tracker_message_key("Trumped: see https://a.example/1") == tracker_message_key("trumped: see <url>")
    key = tracker_message_key("Unregistered torrent!")
    assert key == "unregistered torrent" and tracker_message_key(key) == key

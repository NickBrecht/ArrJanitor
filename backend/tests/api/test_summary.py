"""SPEC 8.9: the sentence says what happened, then what follows, with real values and nothing guessed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.api.schemas import CandidateOut
from arrjanitor.services import summary

T = datetime(2026, 12, 3, 15, tzinfo=UTC)
NOW = datetime(2026, 12, 28, tzinfo=UTC)


def media(**kw: object) -> dict:
    return {
        "instance_id": 1,
        "media_type": "episode",
        "media_id": 1,
        "title": "Harbor City - S01E03",
        "status": "replaced",
        "imported_at": T - timedelta(days=30),
        "replaced_at": T,
        "replaced_by_download_id": "bb",
        "replaced_by_title": "Harbor.City.S01E03.2160p",
        **kw,
    }


def cand(*codes: str, **kw: object) -> CandidateOut:
    base = dict(
        id=1, client_id=1, client_name="deluge", hash="aa", name="Harbor.City.S01E03.1080p", size_bytes=5,
        reclaimable_bytes=5, status="waiting", decision="waiting", superseded_at=T, eligible_at=None, rule_id=1,
        rule_name="Default", tracker_host="tracker.example.org", planned_action="remove_with_data", delete_data=True,
        action_tag=None, shares_data_with=[], shares_data_with_other_clients=[], seeding_time_s=86400, ratio=0.4,
        completed_at=T - timedelta(days=30), media_server_checks=[], instance_ids=[1], media=[media()],
        reasons=[{"code": c, "message": "m."} for c in codes], decided_by=None, decided_at=None, executed_at=None,
        result_message=None, created_at=T, updated_at=T,
    )  # fmt: skip
    return CandidateOut(**{**base, **kw})


BY = "Replaced on 3 Dec 2026 by Harbor.City.S01E03.2160p; "
UNREG = {
    "kind": "unregistered", "rule_id": None, "planned_action": "remove_keep_data", "delete_data": False,
    "unregistered": {
        "tracker_host": "tracker.example.net", "message": "Unregistered torrent", "since": T, "scans": 12,
        "required_scans": 3, "confirmed_from": T + timedelta(days=2), "data_choice": "keep",
    },
}  # fmt: skip
SAYS = "tracker.example.net says 'Unregistered torrent' since 3 Dec 2026 (12 scans); "
GONE = {
    "client_id": 1, "client_name": "deluge", "hash": "cc", "name": "Harbor.City.XSEED", "last_seen_at": T,
    "hold_until": T + timedelta(days=1),
}  # fmt: skip


@pytest.mark.parametrize(
    ("c", "text"),
    [
        (
            cand("seed_time_not_met", eligible_at=T + timedelta(days=9)),
            BY + "waits for more seeding time (tracker.example.org), until 12 Dec 2026 at the earliest.",
        ),
        (
            cand("ratio_not_met", "grace_not_elapsed", tracker_host=None),
            BY + "waits for a higher ratio (now 0.40) and the grace period.",
        ),
        (cand("ratio_not_met", ratio=None, tracker_host=None), BY + "waits for a higher ratio."),
        (
            cand("no_tracker_host", "seed_time_not_met", tracker_host=None),
            BY + "the client reports no tracker for it, so remove it by hand or exclude it.",
        ),
        (
            cand("vanished_sharer", shares_data_with_vanished=[GONE]),
            BY + "waits until 4 Dec 2026, because Harbor.City.XSEED has the same data and recently left the list of "
            "deluge.",
        ),
        (
            cand(status="pending_approval", media=[media(replaced_by_title=None)]),
            "Replaced on 3 Dec 2026; waits for your approval to remove the torrent and its data.",
        ),
        (
            cand(status="done", executed_at=T, media=[media(), media(media_id=2)]),
            "All 2 items replaced, the last on 3 Dec 2026 by Harbor.City.S01E03.2160p; removed with its data on "
            "3 Dec 2026.",
        ),
        (cand("report_mode", status="eligible", media=[]), "Replaced on 3 Dec 2026; passes every check; report mode "
         "does not remove the torrent and its data."),
        (cand("unregistered_not_persistent", **UNREG), SAYS + "waits until it has been seen in 3 scans and until "
         "5 Dec 2026."),
        (cand("unregistered_tracker_hold", **UNREG), SAYS + "held back, because many torrents of this tracker were "
         "reported at once."),
        (
            cand(status="pending_approval", **UNREG),
            SAYS + "waits for your approval to remove the torrent and keep its data, unless you choose to delete it.",
        ),
        (cand(status="not_superseded", **UNREG), SAYS + "no longer reported as removed."),
    ],
)  # fmt: skip
def test_sentence(c: CandidateOut, text: str) -> None:
    assert summary.sentence(c) == text


def test_every_status_and_reason_gives_a_sentence() -> None:
    from arrjanitor.api.schemas import CandidateStatus
    from arrjanitor.contracts.models import ReasonCode

    for extra in ({}, UNREG, {"planned_action": None, "media": []}):
        for status in CandidateStatus:
            for code in ReasonCode:
                s = summary.sentence(cand(code.value, status=status.value, **extra))
                assert s.endswith(".") and "None" not in s and ".." not in s and "  " not in s, s


def note(c: CandidateOut, added: datetime | None = None, state: str = "seeding") -> list[str]:
    return [n.message for n in summary.notes(c, added, state, NOW)]


def test_seeding_clock_note() -> None:
    imported = T - timedelta(days=30)
    (m,) = note(cand(), added=T)
    assert "Imported on 3 Nov 2026" in m and "has it since 3 Dec 2026" in m and "24 hours of seeding" in m
    (m,) = note(cand(), added=imported)  # one day counted in 55
    assert "paused" in m and "complete since 3 Nov 2026" in m
    assert note(cand(seeding_time_s=40 * 86400), added=imported) == []
    assert note(cand(), added=imported, state="paused") == []
    assert note(cand(seeding_time_s=None), added=T) == []
    assert note(cand(media=[], completed_at=None)) == []


D = 86400.0


@pytest.mark.parametrize(
    ("code", "unit", "have", "need", "text"),
    [
        ("seed_time_not_met", "seconds", 5.7 * D, 7 * D, "seeded 5.7 of 7 days"),
        ("seed_time_not_met", "seconds", 7 * D - 1, 7 * D, "seeded 6.9 of 7 days"),  # never rounded up to "met"
        ("seed_time_not_met", "seconds", 3600, 24 * 3600, "seeded 1 of 24 hours"),
        ("ratio_not_met", "ratio", 0.95, 1.0, "ratio 0.95 of 1"),
        ("ratio_not_met", "ratio", 0.999, 1.0, "ratio 0.99 of 1"),
        ("seed_data_unknown", "seconds", None, 7 * D, "seeding time unknown, 7 days needed"),
        ("seed_data_unknown", "ratio", None, 1.5, "ratio unknown, 1.5 needed"),
        ("grace_not_elapsed", "seconds", 2 * D, 4 * D, "2 of 4 days since it was replaced"),
        ("unregistered_not_persistent", "scans", 2, 3, "reported in 2 of 3 scans"),
        ("unregistered_not_persistent", "seconds", 7200, 48 * 3600, "reported for 0 of 2 days"),
    ],
)
def test_unmet_rules_in_words(code: str, unit: str, have: float | None, need: float, text: str) -> None:
    from arrjanitor.contracts.engine import UnmetRule, UnmetUnit
    from arrjanitor.contracts.models import ReasonCode

    assert summary.unmet(UnmetRule(ReasonCode(code), UnmetUnit(unit), have, need)) == text


def test_approved_in_advance_and_withdrawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    a = {
        "approved_by": "user:admin", "approved_at": T, "action": "remove_with_data", "delete_data": True,
        "unaccounted_files": 0, "ready_at_when_approved": None, "ready_at": None,
        "expected_removal_at": datetime(2027, 1, 4, 19, tzinfo=UTC),
    }  # fmt: skip
    text = summary.sentence(cand("seed_time_not_met", advance_approval=a))
    assert text.endswith("; approved in advance, the daily check removes it on 5 Jan 2027 04:00."), text
    text = summary.sentence(cand("awaits_daily_check", status="approved", advance_approval=a))
    assert text == BY + "passes every check; approved in advance, the daily check removes it on 5 Jan 2027 04:00."
    text = summary.sentence(cand("seed_time_not_met", advance_approval={**a, "expected_removal_at": None}))
    assert text.endswith("; approved in advance, the daily check removes it when it is ready."), text
    gone = {
        "at": T, "from_action": "remove_with_data", "to_action": None, "cause": "returned", "in_advance": True,
        "message": "Your approval in advance was withdrawn: it was gone from the client and came back.",
    }  # fmt: skip
    text = summary.sentence(cand("seed_time_not_met", approval_revoked=gone))
    assert text.endswith("; your approval in advance was withdrawn: it was gone from the client and came back.")


def test_no_seeding_words_for_unregistered_torrents() -> None:
    """The owner read "seeding time unknown" as a duty that is not met. Every code of that path, with and without
    numbers."""
    from arrjanitor.contracts.engine import UnmetRule, UnmetUnit
    from arrjanitor.contracts.models import ReasonCode

    codes = [
        x
        for x in ReasonCode
        if x.value.startswith(("unregistered", "listing_", "auto_")) or x is ReasonCode.AWAITS_FULL_SCAN
    ]
    assert len(codes) >= 14
    for code in codes:
        text = summary.sentence(cand(code.value, **UNREG))
        assert "seed" not in text and "ratio" not in text and "its safety rules" not in text, (code, text)
    for code in (x for x in codes if x.value.startswith("unregistered")):
        for unit, have, need in ((None, None, None), (UnmetUnit.SECONDS, 3600, 7200), (UnmetUnit.SCANS, 1, 3)):
            text = summary.unmet(UnmetRule(code, unit, have, need))
            assert "seed" not in text and "ratio" not in text, (code, text)

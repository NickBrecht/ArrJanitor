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

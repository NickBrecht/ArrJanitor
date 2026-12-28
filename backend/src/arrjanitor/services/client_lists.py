"""Trusting a client's torrent list (SPEC 4.6) and torrents that vanished recently (SPEC 6.4c).

A torrent missing from a list stops protecting the data it shares, so a wrong list is worse than no list.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.api.schemas import CandidateStatus, ClientListHoldReason
from arrjanitor.contracts import models as c
from arrjanitor.db import models

from .audit import audit

DROP_MIN = 10  # both must be reached for "dropped" ...
DROP_PERCENT = 10
ALL_GONE_MIN = 3  # ... or none of at least this many known torrents is listed
ACCEPT_TTL = timedelta(hours=24)

# SPEC 4.6 L4 and section 7 step 6 (seconds; tests set them to 0)
SETTLE_S = 5.0
SETTLE_MISSING_S = 30.0  # when any known torrent is missing from the list
SETTLE_LISTS = 4  # including the scan's own
CONFIRM_TRIES = 3
CONFIRM_PAUSE_S = 2.0

REMOVALS = frozenset({c.RuleAction.REMOVE_WITH_DATA.value, c.RuleAction.REMOVE_KEEP_DATA.value})


class ListNotTrustedError(Exception):
    """Message is safe."""

    def __init__(self, reason: ClientListHoldReason, message: str, *, known: int, listed: int, missing: int) -> None:
        super().__init__(message)
        self.reason, self.known, self.listed, self.missing = reason, known, listed, missing
        self.identity: str | None = None


@dataclass(frozen=True)
class Verdict:
    accepted: bool  # trusted only because the owner accepted the new count


def _dropped(known: int, missing: int) -> bool:
    return missing >= DROP_MIN and missing * 100 >= known * DROP_PERCENT


def judge(known: AbstractSet[str], listed: AbstractSet[str], accepted_count: int | None = None) -> Verdict:
    """L1 and L3. Raises ListNotTrustedError."""
    missing = len(known - listed)
    n_known, n = len(known), len(listed)
    if known and not listed:
        reason = ClientListHoldReason.EMPTY
        msg = f"the client listed no torrents, but {n_known:,} are known"
    elif _dropped(n_known, missing) or (n_known >= ALL_GONE_MIN and missing == n_known):
        reason = ClientListHoldReason.DROPPED
        msg = f"{missing:,} of {n_known:,} known torrents are missing from the client's list"
    else:
        return Verdict(accepted=False)
    if accepted_count is not None and not (n == 0 and accepted_count > 0):
        if not _dropped(accepted_count, accepted_count - n):
            return Verdict(accepted=True)
    raise ListNotTrustedError(
        reason,
        f"{msg}; the list is not trusted and nothing is done (is the client still starting?). If they are really gone, "
        "accept the new count on the download client",
        known=n_known,
        listed=n,
        missing=missing,
    )


def known_hashes(db: Session, client_id: int, now: datetime) -> frozenset[str]:
    """Torrents this client is expected to list: last snapshot plus held vanished ones, minus our own removals."""
    rows = set(db.scalars(select(models.Torrent.hash).where(models.Torrent.client_id == client_id)))
    rows |= {v.hash for v in _held(db, client_id, now)}
    ours = db.execute(
        select(models.Candidate.hash, models.Candidate.planned_action).where(
            models.Candidate.client_id == client_id, models.Candidate.status == CandidateStatus.DONE.value
        )
    )
    return frozenset(rows - {h for h, action in ours if action in REMOVALS})


def accepted_count(row: models.DownloadClient, now: datetime) -> int | None:
    a = row.list_accepted
    if not a or now - datetime.fromisoformat(a["at"]) > ACCEPT_TTL:
        return None
    return int(a["listed"])


def check_identity(row: models.DownloadClient, identity: str | None, listed: int, known: int, now: datetime) -> None:
    if identity is None or row.daemon_identity is None or identity == row.daemon_identity:
        return
    if accepted_count(row, now) is not None and (row.list_accepted or {}).get("identity") == identity:
        return
    err = ListNotTrustedError(
        ClientListHoldReason.DAEMON_CHANGED,
        "the client is connected to another daemon than before; nothing is done until you accept it on the download "
        "client or connect the previous one",
        known=known,
        listed=listed,
        missing=0,
    )
    err.identity = identity
    raise err


def hold(db: Session, row: models.DownloadClient, err: ListNotTrustedError, now: datetime, run_id: int | None) -> None:
    """L2: store the hold; one audit entry when it starts or its reason changes. The caller commits."""
    old = row.list_hold
    started = old is None or old.get("reason") != err.reason.value
    row.list_hold = {
        "reason": err.reason.value,
        "known": err.known,
        "listed": err.listed,
        "missing": err.missing,
        "since": now.isoformat() if old is None else old["since"],
        "last_seen_at": now.isoformat(),
        "identity": err.identity,
    }
    if row.list_accepted is not None:  # the owner accepted something else than what the client shows now
        row.list_accepted = None
    if started:
        audit(
            db,
            actor="system",
            event="client_list_held",
            result="failed",
            run_id=run_id,
            client_id=row.id,
            client_name=row.name,
            message=f"{row.name}: {err}",
            details={k: row.list_hold[k] for k in ("reason", "known", "listed", "missing")},
            commit=False,
        )


def trust(row: models.DownloadClient, identity: str | None = None) -> None:
    if row.list_hold is not None:
        row.list_hold = None
    if row.list_accepted is not None:
        row.list_accepted = None
    if identity is not None and row.daemon_identity != identity:
        row.daemon_identity = identity


def forget(row: models.DownloadClient) -> None:
    """The client's address changed: what was held or accepted belonged to the old one."""
    row.list_hold = row.list_accepted = row.daemon_identity = None


# ------------------------------------------------------------------------------------- vanished (6.4c)


def _held(db: Session, client_id: int, now: datetime) -> list[models.VanishedTorrent]:
    return list(
        db.scalars(
            select(models.VanishedTorrent).where(
                models.VanishedTorrent.client_id == client_id,
                models.VanishedTorrent.vanished_at > now - c.VANISHED_HOLD,
            )
        )
    )


def _info(
    row: models.Torrent | models.VanishedTorrent, files: list[Any] | None, sizes: list[Any] | None
) -> c.TorrentInfo:
    return c.TorrentInfo(
        client_id=row.client_id,
        hash=row.hash,
        name=row.name,
        save_path=row.save_path,
        content_path=row.content_path,
        size_bytes=row.size_bytes,
        state=c.TorrentState.UNKNOWN,
        progress=1.0,
        is_complete=True,
        added_at=None,
        completed_at=None,
        seeding_time=None,
        ratio=None,
        uploaded_bytes=None,
        trackers=(),
        category=None,
        files=tuple(files) if files is not None else None,
        file_sizes=tuple(sizes) if sizes is not None else None,
    )


def valid_files(row: models.Torrent) -> tuple[list[Any] | None, list[Any] | None]:
    """The cached file list only while it is valid for the row's name + size (SPEC 4.4 cache rule)."""
    if (
        row.files is None
        or row.file_sizes is None
        or len(row.files) != len(row.file_sizes)
        or (row.files_for_name, row.files_for_size) != (row.name, row.size_bytes)
    ):
        return None, None
    return list(row.files), list(row.file_sizes)


def vanished(
    db: Session, snapshot: c.ScanSnapshot, accepted: AbstractSet[int], now: datetime
) -> tuple[c.VanishedTorrent, ...]:
    """Torrents missing from this run's lists that still make data deletes wait: the ones missing for the first time
    and the ones on hold from earlier runs. ``accepted``: clients whose new count the owner accepted."""
    out: list[c.VanishedTorrent] = []
    for cs in snapshot.clients:
        if cs.client_id in accepted:
            continue
        listed = {t.hash for t in cs.torrents}
        expected = known_hashes(db, cs.client_id, now)
        held = {v.hash: v for v in _held(db, cs.client_id, now)}
        for h, v in held.items():
            if h not in listed:
                info = _info(v, v.files, v.file_sizes)
                out.append(c.VanishedTorrent(info, v.last_seen_at, v.vanished_at + c.VANISHED_HOLD))
        for t in db.scalars(select(models.Torrent).where(models.Torrent.client_id == cs.client_id)):
            if t.hash not in listed and t.hash in expected and t.hash not in held:
                out.append(c.VanishedTorrent(_info(t, *valid_files(t)), t.last_seen_at, now + c.VANISHED_HOLD))
    return tuple(sorted(out, key=lambda v: (v.torrent.client_id, v.torrent.hash)))


def store_vanished(db: Session, row: models.Torrent, now: datetime) -> None:
    files, sizes = valid_files(row)
    db.merge(
        models.VanishedTorrent(
            client_id=row.client_id,
            hash=row.hash,
            name=row.name,
            size_bytes=row.size_bytes,
            save_path=row.save_path,
            content_path=row.content_path,
            files=files,
            file_sizes=sizes,
            last_seen_at=row.last_seen_at,
            vanished_at=now,
        )
    )


def prune_vanished(db: Session, client_id: int, listed: AbstractSet[str], now: datetime, everything: bool) -> None:
    """Drop holds that ended, torrents that are listed again, and (``everything``) all after an accepted count."""
    for v in db.scalars(select(models.VanishedTorrent).where(models.VanishedTorrent.client_id == client_id)):
        if everything or v.hash in listed or v.vanished_at <= now - c.VANISHED_HOLD:
            db.delete(v)

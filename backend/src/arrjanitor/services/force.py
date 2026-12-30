"""Forced removals (SPEC 6.8): the preview, its confirmation, and the comparison with what a fresh scan finds.

Everything the owner confirms is a list of ``Facts``, one per torrent. A preview makes them from stored candidates, the
run makes them again from the engine's fresh decisions, and ``worse`` decides whether the confirmation still holds.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.api.schemas import CandidateStatus, ForceItemIn, ForceStatus
from arrjanitor.contracts.engine import FORCE_MAX_TORRENTS, CandidateDecision, ForceOrder
from arrjanitor.contracts.models import CandidateKind, DataChoice, Mode, ReasonCode
from arrjanitor.db import models

from . import lifecycle

TTL = timedelta(minutes=10)
PREVIEWED = "previewed"
S = CandidateStatus
Key = tuple[int, str]
_OPEN = frozenset({S.WAITING, S.ELIGIBLE, S.PENDING_APPROVAL, S.APPROVED, S.FAILED})
_REMOVALS = ("remove_with_data", "remove_keep_data")
_DATA_ONLY = frozenset({ReasonCode.VANISHED_SHARER.value, ReasonCode.FILE_LISTS_INCOMPLETE.value})
REPORT_MODE = "Report only never removes anything; change the mode first."


@dataclass(frozen=True)
class Facts:
    """What the owner confirms about one torrent."""

    client_id: int
    hash: str
    name: str
    kind: str
    tracker_host: str | None
    rule_id: int | None
    action: str
    delete_data: bool
    bytes_freed: int
    unaccounted_files: int
    unmet: tuple[tuple[str, str | None, float | None, float | None], ...]  # (code, unit, have, need)
    rare: bool  # few seeders, or an unknown number (6.9)
    hit_and_run: bool  # the seeding rule is not met and the tracker may count that (W4)
    group: tuple[Key, ...]  # the other members that go with it; () when its data is kept

    @property
    def key(self) -> Key:
        return self.client_id, self.hash

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Facts:
        return cls(
            **{
                "rare": False,
                **d,
                "unmet": tuple(tuple(x) for x in d["unmet"]),
                "group": tuple((int(k[0]), str(k[1])) for k in d["group"]),
            }
        )


def from_decision(d: CandidateDecision, keep_data: bool) -> Facts:
    deletes = d.delete_data and not keep_data
    action = d.action.value if d.action is not None else ""
    return Facts(
        client_id=d.assessment.key[0],
        hash=d.assessment.key[1],
        name=d.assessment.name,
        kind=d.kind.value,
        tracker_host=d.tracker_host,
        rule_id=d.rule_id,
        action="remove_keep_data" if action == "remove_with_data" and not deletes else action,
        delete_data=deletes,
        bytes_freed=d.reclaimable_bytes if deletes else 0,
        unaccounted_files=d.assessment.unaccounted_files,
        unmet=tuple((u.code.value, u.unit.value if u.unit else None, u.have, u.need) for u in d.unmet),
        rare=d.rare,
        hit_and_run=d.hit_and_run,
        group=tuple(sorted(d.data_group)) if deletes else (),
    )


def _from_candidate(c: models.Candidate, delete_data: bool) -> Facts:
    group = tuple(sorted((int(k[0]), str(k[1])) for k in c.data_group or ())) if delete_data else ()
    return Facts(
        client_id=c.client_id,
        hash=c.hash,
        name=c.name,
        kind=c.kind,
        tracker_host=c.tracker_host,
        rule_id=c.rule_id,
        action="remove_with_data" if delete_data else "remove_keep_data",
        delete_data=delete_data,
        bytes_freed=c.size_bytes if delete_data else 0,
        unaccounted_files=c.unaccounted_files,
        unmet=tuple((u["code"], u["unit"], u["have"], u["need"]) for u in c.unmet or ()),
        rare=bool(c.rare),
        hit_and_run=bool(c.hit_and_run),
        group=group,
    )


def _shortfall(have: float | None, need: float | None) -> float:
    if have is None:
        return float("inf")
    return max(0.0, (need or 0.0) - have)


def worse(seen: Facts, now: Facts) -> str | None:
    """W6: why the confirmation of ``seen`` does not cover ``now``; None when it does. Better is fine."""
    if now.kind != seen.kind:
        return "the reason for the removal changed"
    if (now.tracker_host, now.rule_id) != (seen.tracker_host, seen.rule_id):
        return "another tracker rule applies to it now"
    if not lifecycle.approval_covers(seen.action, seen.delete_data, now.action, now.delete_data):
        return "it would delete more than you confirmed"
    if now.bytes_freed > seen.bytes_freed:
        return "more data would be deleted than you confirmed"
    if now.unaccounted_files > seen.unaccounted_files:
        return "it holds more videos that were never imported than you were shown"
    if now.delete_data and now.group != seen.group:
        return "other torrents share its data now"
    if now.rare and not seen.rare:
        return "it has few seeders now, and you were not shown that"
    if now.hit_and_run and not seen.hit_and_run:
        return "its tracker may count this as a hit and run now, and you were not shown that"
    before = {(code, unit): (have, need) for code, unit, have, need in seen.unmet}
    for code, unit, have, need in now.unmet:
        if (code, unit) not in before:
            return "it misses a rule that you were not shown"
        if unit is not None and _shortfall(have, need) > _shortfall(*before[(code, unit)]) + 1e-6:
            return "it is further from meeting its rule than you were shown"
    return None


# ----------------------------------------------------------------------------------------------- the preview


@dataclass
class Line:
    """One torrent of a preview."""

    cand: models.Candidate
    facts: Facts
    requested: bool
    keep_data: bool
    data_message: str
    blockers: list[dict[str, str]]
    not_included: list[Key]

    @property
    def group_id(self) -> str | None:
        if not self.facts.group:
            return None
        k = min([self.facts.key, *self.facts.group])
        return f"{k[0]}:{k[1]}"


@dataclass
class Preview:
    lines: list[Line]
    refused: str | None


def _state_blockers(c: models.Candidate) -> list[dict[str, str]]:
    status = S(c.status)
    if status in _OPEN:
        return []
    if status is S.SKIPPED:
        return [{"code": ReasonCode.NOT_APPROVED.value, "message": "You skipped it; reset it first"}]
    if status is S.EXCLUDED:
        return [{"code": ReasonCode.EXCLUDED_HASH.value, "message": "It is excluded; reset it first"}]
    if status is S.KEPT and c.force_blockers:
        return []  # the reasons say it better
    text = {S.DONE: "It was removed already", S.GONE: "It is no longer in the client"}
    return [
        {
            "code": ReasonCode.STILL_CURRENT.value,
            "message": text.get(status, "It is not a candidate any more: nothing says it can be removed"),
        }
    ]


def _why_kept(c: models.Candidate, asked_to_keep: bool, alone: bool) -> str:
    if alone:
        return "Its files stay: other torrents share them and are not part of this request."
    if asked_to_keep:
        return "Its files stay, as you chose."
    codes = {
        ReasonCode.CROSS_SEED_DATA_KEPT.value,
        ReasonCode.POSSIBLE_LINKED_COPY.value,
        ReasonCode.UNREAD_CLIENT_DATA_KEPT.value,
        ReasonCode.FILE_LIST_UNUSABLE.value,
        ReasonCode.UNREGISTERED_DATA_KEPT.value,
    }
    why = next((r["message"].rstrip(".") for r in c.reasons or () if r.get("code") in codes), None)
    return f"Its files stay. {why}." if why else "Its files stay: that is what its rule says."


def build(db: Session, items: Iterable[ForceItemIn], mode: Mode) -> Preview:
    """W4, W5: from the stored candidates of the last evaluated scan. Unknown ids raise KeyError."""
    items = list({i.id: i for i in items}.values())
    refused = REPORT_MODE if mode is Mode.REPORT else None
    chosen: dict[Key, tuple[models.Candidate, ForceItemIn, bool]] = {}
    for item in items:
        c = db.get(models.Candidate, item.id)
        if c is None:
            raise KeyError(item.id)
        chosen[(c.client_id, c.hash)] = (c, item, True)
    for c, item, _ in list(chosen.values()):
        if item.whole_group and c.delete_data and item.delete_data is not False:
            for cid, h in c.data_group or ():
                key = (int(cid), str(h))
                if key in chosen:
                    continue
                m = db.scalar(
                    select(models.Candidate).where(
                        models.Candidate.client_id == key[0], models.Candidate.hash == key[1]
                    )
                )
                if m is not None:
                    chosen[key] = (m, ForceItemIn(id=m.id, whole_group=True), False)
    deleting = {
        key
        for key, (c, item, _) in chosen.items()
        if c.planned_action in _REMOVALS and c.delete_data and item.delete_data is not False
    }
    lines: list[Line] = []
    for key, (c, item, requested) in chosen.items():
        group = {(int(k[0]), str(k[1])) for k in c.data_group or ()} if c.delete_data else set()
        missing = sorted(group - deleting)
        wants = key in deleting and not missing
        alone = key in deleting and bool(missing)
        blockers = _state_blockers(c)
        choice = (c.unregistered or {}).get("data_choice")
        if item.delete_data is True and not c.delete_data:
            if c.kind != CandidateKind.UNREGISTERED.value or choice == DataChoice.KEEP_REQUIRED.value:
                text = "Its files may still be in use or are kept by its rule; they are not deleted by force"
                blockers.append({"code": ReasonCode.UNREGISTERED_DATA_KEPT.value, "message": text})
            else:
                wants = True
        if c.planned_action is not None and c.planned_action not in _REMOVALS:
            text = f"Its rule does not remove torrents (action: {c.planned_action}); change the rule first"
            blockers.append({"code": ReasonCode.NOT_APPROVED.value, "message": text})
        if S(c.status) in _OPEN or S(c.status) is S.KEPT:
            blockers += [b for b in c.force_blockers or () if wants or b["code"] not in _DATA_ONLY]
        if wants:
            message = "Its files are deleted from the disk."
            if group:
                message = f"Its files are deleted together with the {len(group)} other torrent(s) that share them."
        else:
            message = _why_kept(c, item.delete_data is False, alone)
        lines.append(
            Line(c, _from_candidate(c, wants), requested, not wants, message, blockers, missing if alone else [])
        )
    lines.sort(key=lambda x: (not x.requested, x.cand.name.casefold(), x.cand.id))
    n = len(lines)
    if refused is None and n > FORCE_MAX_TORRENTS:
        refused = f"This is {n} torrents; at most {FORCE_MAX_TORRENTS} can be forced at once. Choose fewer."
    blocked = [x for x in lines if x.blockers]
    if refused is None and blocked:
        first = blocked[0]
        more = f" (and {len(blocked) - 1} more)" if len(blocked) > 1 else ""
        refused = f"{first.cand.name} cannot be forced{more}: {first.blockers[0]['message'].rstrip('.')}."
    return Preview(lines, refused)


def store(db: Session, preview: Preview, items: Iterable[ForceItemIn], now: datetime) -> models.ForceRequest:
    """A confirmation for exactly this preview; ``token`` gives its token. The caller commits."""
    row = models.ForceRequest(
        token_hash="",
        status=PREVIEWED,
        created_at=now,
        expires_at=now + TTL,
        orders=[
            {
                "candidate_id": x.cand.id,
                "keep_data": x.keep_data,
                "choose_delete": not x.keep_data and not x.cand.delete_data,
                "facts": x.facts.to_json(),
            }
            for x in preview.lines
        ],
        items=[i.model_dump(mode="json") for i in items],
    )
    db.add(row)
    db.flush()
    row.token_hash = _hash(_make_token(row.id, now))
    db.flush()
    return row


# Only the hash of a token is stored. A refused request has to show the token of its new preview on every poll, so
# tokens are derived from a key that lives in this process only; after a restart they can be confirmed, not shown again.
_KEY = secrets.token_bytes(32)


def _make_token(row_id: int, created_at: datetime) -> str:
    mac = hmac.new(_KEY, f"{row_id} {created_at.timestamp():.6f}".encode(), hashlib.sha256)
    return f"{row_id}.{mac.hexdigest()}"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token(req: models.ForceRequest) -> str | None:
    """The token of a stored preview; None after a restart."""
    value = _make_token(req.id, req.created_at)
    return value if hmac.compare_digest(_hash(value), req.token_hash) else None


def find(db: Session, value: str) -> models.ForceRequest | None:
    """The request that ``value`` confirms. The number in front only finds the row; the comparison is constant-time."""
    number = value.partition(".")[0]
    row = (
        db.get(models.ForceRequest, int(number)) if number.isascii() and number.isdigit() and len(number) < 16 else None
    )
    return row if row is not None and hmac.compare_digest(_hash(value), row.token_hash) else None


def prune(db: Session, now: datetime) -> None:
    """Previews nobody confirmed are of no use after a day; confirmed requests stay as a record."""
    old = models.ForceRequest.created_at < now - timedelta(days=1)
    db.query(models.ForceRequest).filter(models.ForceRequest.status == PREVIEWED, old).delete()


# -------------------------------------------------------------------------------------------------- the run


def orders(req: models.ForceRequest) -> list[ForceOrder]:
    return [
        ForceOrder((o["facts"]["client_id"], o["facts"]["hash"]), keep_data=bool(o["keep_data"])) for o in req.orders
    ]


def choices(req: models.ForceRequest) -> dict[Key, bool]:
    """Data choices for unregistered torrents (5.7 U7) that the confirmation carries."""
    return {
        (o["facts"]["client_id"], o["facts"]["hash"]): not o["keep_data"]
        for o in req.orders
        if o["facts"]["kind"] == CandidateKind.UNREGISTERED.value
    }


def changed(req: models.ForceRequest, decisions: Iterable[CandidateDecision]) -> list[tuple[str, str]]:
    """W6: (torrent name, why) for everything that is worse in the fresh scan than in the confirmed preview."""
    by_key = {d.assessment.key: d for d in decisions}
    out = []
    for o in req.orders:
        seen = Facts.from_json(o["facts"])
        d = by_key.get(seen.key)
        if d is None:
            out.append((seen.name, "it is not a candidate any more"))
            continue
        why = worse(seen, from_decision(d, bool(o["keep_data"])))
        if why:
            out.append((seen.name, why))
    return out


def differs(req: models.ForceRequest, current: Preview) -> str | None:
    """The same comparison before any scan, with what is stored now (the owner may have looked at an old page)."""
    now = {x.facts.key: x.facts for x in current.lines}
    seen = [Facts.from_json(o["facts"]) for o in req.orders]
    if set(now) != {s.key for s in seen}:
        return "other torrents belong to this removal now"
    return next((f"{s.name}: {why}" for s in seen if (why := worse(s, now[s.key]))), None)


def recover(db: Session) -> None:
    """After a restart: a request that was queued or running did not finish. Nothing is repeated."""
    for r in db.scalars(select(models.ForceRequest).where(models.ForceRequest.status.in_(("queued", "running")))):
        r.status = ForceStatus.FAILED.value
        r.message = "ArrJanitor was restarted before this was finished. Look at Activity, then ask again if needed."

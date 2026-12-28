"""Superseded cross-seeds (SPEC 5.6, X1-X8): proof through arr-grabbed torrents.

A torrent no arr grabbed is examined only when at least one of its media files has the same file key (base name
NFC + case-folded, exact size, >= 1 MiB) as a media file of a grabbed torrent (a *parent*). It is superseded only
when every file has a known size, every media file has a parent, and every parent is superseded (X2), with the
X7/X7b re-checks and the media-server check (X8). Everything else keeps the torrent.

Cost (X14): one index over the grabbed torrents' media files (plus absent parents), then one lookup per media file
of each not-grabbed torrent; absent parents are joined only to their own children.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from arrjanitor.contracts.engine import CrossSeedParent, MediaAssessment, Reason, TorrentAssessment, TorrentKey
from arrjanitor.contracts.models import (
    CrossSeedInput,
    MediaRef,
    MediaStatus,
    PersistedParent,
    ReasonCode,
    TorrentInfo,
    TorrentState,
    normalize_hash,
    normalize_path,
)

from ._common import fmt_dt, fold_name, title_list

MEDIA_MIN_BYTES = 1 << 20  # the F3 threshold (SPEC 6.4): smaller files are ignored on both sides

FileKey = tuple[str, int]
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def media_keys(t: TorrentInfo, *, parent: bool = False) -> tuple[list[FileKey], bool]:
    """(media file keys, every file has a known size). Without a file list the torrent counts as one file named
    after it (single-file torrents), but its sizes are not "known" for X2(a). A file with size None is never a key
    (X2a); a child with one still gets the file-less fallback key, for lookup only (it fails X2(a) anyway), while a
    ``parent`` with a file list never gets it: a parent proves nothing through a file whose size is unknown."""
    if t.files:
        sizes = t.file_sizes if t.file_sizes is not None and len(t.file_sizes) == len(t.files) else None
        keys: list[FileKey] = []
        for i, f in enumerate(t.files):
            size = None if sizes is None else sizes[i]
            name = posixpath.basename((normalize_path(f) or "").rstrip("/"))
            if name and isinstance(size, int) and size >= MEDIA_MIN_BYTES:
                keys.append((fold_name(name), size))
        known = sizes is not None and all(isinstance(s, int) and s >= 0 for s in sizes)
        if not known and not parent:  # lookup only (shows the parent); unknown sizes are never proof (X2a)
            keys += _fallback(t)
        return list(dict.fromkeys(keys)), known
    return _fallback(t), False


def _fallback(t: TorrentInfo) -> list[FileKey]:
    base = posixpath.basename(normalize_path(t.content_path) or "") or t.name
    if base and isinstance(t.size_bytes, int) and t.size_bytes >= MEDIA_MIN_BYTES:
        return [(fold_name(base), t.size_bytes)]
    return []


@dataclass(slots=True)
class _Parent:
    key: TorrentKey
    name: str
    present: bool
    superseded: bool
    superseded_at: datetime | None
    headline: ReasonCode
    headline_text: str
    instance_ids: tuple[int, ...]
    media: tuple[MediaAssessment, ...]
    children: frozenset[TorrentKey] | None  # absent parents: only these children may use it (X6)
    server_hash: str | None  # hash whose import history feeds the media-server paths (X8), if any


@dataclass(slots=True)
class CrossSeedIndex:
    """File key -> parents. Built once per detect() call."""

    by_key: dict[FileKey, list[_Parent]] = field(default_factory=lambda: defaultdict(list))

    def lookup(self, child: TorrentKey, key: FileKey) -> list[_Parent]:
        return [p for p in self.by_key.get(key, ()) if p.children is None or child in p.children]


def absent_torrent(p: PersistedParent) -> TorrentInfo:
    return TorrentInfo(
        client_id=p.client_id,
        hash=p.hash,
        name=p.name,
        save_path="",
        content_path="",
        size_bytes=p.size_bytes,
        state=TorrentState.SEEDING,
        progress=1.0,
        is_complete=True,  # X7: completion assumed
        added_at=None,
        completed_at=None,
        seeding_time=None,
        ratio=None,
        uploaded_bytes=None,
        trackers=(),
        category=None,
        tags=(),
        files=p.files,
        file_sizes=p.file_sizes,
    )


def build_index(
    grabbed: Sequence[tuple[TorrentInfo, TorrentAssessment]],
    inputs: CrossSeedInput,
    present: set[TorrentKey],
    assess: Callable[[TorrentInfo], TorrentAssessment],
    library_status: Callable[[MediaRef], tuple[MediaStatus | None, str]],
    loaded_instances: set[int],
    arr_failed: bool,
    in_history: Callable[[str], bool],
) -> CrossSeedIndex:
    idx = CrossSeedIndex()
    seen: dict[TorrentKey, _Parent] = {}
    linked: set[tuple[FileKey, TorrentKey]] = set()
    for t, a in grabbed:
        if t.file_list_problem:  # X2a: no usable file list, nothing to match: never a parent
            continue
        p = seen.get(a.key)
        if p is None:
            head = a.reasons[0]
            p = seen[a.key] = _Parent(
                a.key, a.name, True, a.superseded, a.superseded_at, head.code, head.message, a.instance_ids, a.media,
                None, a.key[1],
            )  # fmt: skip
        keys, _ = media_keys(t, parent=True)
        for k in keys:
            if (k, p.key) not in linked:
                linked.add((k, p.key))
                idx.by_key[k].append(p)
    for pp in inputs.absent_parents:
        h = normalize_hash(pp.hash) or ""
        key = (pp.client_id, h)
        if key in present or key in seen or not pp.children:
            continue
        p = _verify_absent(pp, key, assess, library_status, loaded_instances, arr_failed, in_history)
        seen[key] = p
        t = absent_torrent(pp)
        keys, _ = media_keys(t, parent=True)
        for k in keys:
            if (k, key) not in linked:
                linked.add((k, key))
                idx.by_key[k].append(p)
    return idx


def _verify_absent(
    pp: PersistedParent,
    key: TorrentKey,
    assess: Callable[[TorrentInfo], TorrentAssessment],
    library_status: Callable[[MediaRef], tuple[MediaStatus | None, str]],
    loaded_instances: set[int],
    arr_failed: bool,
    in_history: Callable[[str], bool],
) -> _Parent:
    """X7: re-derive an absent parent's verdict every run."""
    children = frozenset((cid, normalize_hash(h) or "") for cid, h in pp.children)
    if in_history(key[1]):  # 5.2 on the persisted files, completion assumed
        a = assess(absent_torrent(pp))
        head = a.reasons[0]
        return _Parent(
            key, pp.name, False, a.superseded, a.superseded_at, head.code, head.message, a.instance_ids, a.media,
            children, key[1],
        )  # fmt: skip
    media: list[MediaAssessment] = []
    ok = pp.superseded is True and pp.superseded_at is not None
    code, text = ReasonCode.SUPERSEDED, "superseded when last seen"
    if not ok:
        code, text = ReasonCode.STILL_CURRENT, "was not superseded when last seen (no longer in the arr history)"
    missing_inst = sorted(i for i in pp.instance_ids if i not in loaded_instances)
    if arr_failed or missing_inst or not pp.instance_ids:
        ok, code, text = False, ReasonCode.INSTANCE_UNAVAILABLE, "the instance that grabbed it is not available"
    for m in pp.media:
        status, title = library_status(m)
        if status is MediaStatus.REMOVED or status is MediaStatus.MISSING:
            if ok:
                code = ReasonCode.MEDIA_REMOVED if status is MediaStatus.REMOVED else ReasonCode.MEDIA_FILE_MISSING
                text = (
                    f"{title} is no longer in the library" if status is MediaStatus.REMOVED else f"{title} has no file"
                )
            ok = False
        media.append(
            MediaAssessment(
                m, title, MediaStatus.REPLACED if ok else (status or MediaStatus.UNKNOWN),
                pp.superseded_at or _EPOCH, replaced_at=pp.superseded_at if ok else None,
            )
        )  # fmt: skip
    if not pp.media:
        ok, code, text = False, ReasonCode.CURRENT_FILE_UNMATCHED, "no library items are known for it"
    return _Parent(
        key, pp.name, False, ok, pp.superseded_at if ok else None, code, text, tuple(sorted(pp.instance_ids)),
        tuple(media) if ok else (), children, None,
    )  # fmt: skip


@dataclass(slots=True)
class ChildResult:
    parents: list[_Parent]
    matched: dict[TorrentKey, int]  # parent key -> media files of the child matched to it
    reasons: list[Reason]  # blocking reasons in X2 order (empty = proven)
    blocked: dict[TorrentKey, tuple[ReasonCode, str]]  # per-child parent verdict overrides (X7b)


def examine(
    t: TorrentInfo,
    key: TorrentKey,
    idx: CrossSeedIndex,
    inputs: CrossSeedInput,
    current_sizes: Callable[[_Parent], set[int]],
    queued: bool,
    arr_failed: bool,
) -> ChildResult | None:
    """X1/X2/X4/X7b for one not-grabbed torrent. None = no parent (unchanged, X1)."""
    keys, known = media_keys(t)
    parents: dict[TorrentKey, _Parent] = {}
    matched: dict[TorrentKey, int] = defaultdict(int)
    unmatched = 0
    for k in keys:
        hits = idx.lookup(key, k)
        if not hits:
            unmatched += 1
        for p in hits:
            parents[p.key] = p
            matched[p.key] += 1
    if not parents:
        return None
    ordered = [parents[k] for k in sorted(parents)]
    child_sizes = {s for _, s in keys}
    blocked: dict[TorrentKey, tuple[ReasonCode, str]] = {}
    for p in ordered:
        if not p.superseded:
            continue
        same = sorted(current_sizes(p) & child_sizes)
        if same:  # X7b: the same release is current again
            name = next(n for n, s in keys if s == same[0])
            blocked[p.key] = (
                ReasonCode.STILL_CURRENT,
                f"the library file has the same size as {name}: the same release is current again",
            )
    reasons: list[Reason] = []
    if not inputs.file_lists_complete:
        reasons.append(
            Reason(ReasonCode.FILE_LISTS_INCOMPLETE, "File lists are still being fetched; cross-seeds are not judged")
        )
    if not known or not keys:
        what = "no media file" if known and not keys else "file sizes unknown"
        if t.file_list_problem:
            what = f"file list unusable: {t.file_list_problem}"
        reasons.append(Reason(ReasonCode.CROSS_SEED_UNMATCHED, f"Cross-seed cannot be proven: {what}"))
    elif unmatched:
        reasons.append(
            Reason(
                ReasonCode.CROSS_SEED_UNMATCHED,
                f"{unmatched} of {len(keys)} media files match no arr-grabbed torrent",
            )
        )
    not_sup = [p for p in ordered if not p.superseded or p.key in blocked]
    if not_sup:
        parts = []
        for p in not_sup:
            code, text = blocked.get(p.key, (p.headline, p.headline_text))
            where = "" if p.present else ", removed"
            parts.append(f"'{p.name}' ({code.value}{where}: {text})")
        reasons.append(
            Reason(
                ReasonCode.CROSS_SEED_PARENT_NOT_SUPERSEDED,
                f"Matching arr-grabbed torrent not superseded: {title_list(parts)}",
            )
        )
    if not t.is_complete:
        reasons.append(Reason(ReasonCode.NOT_COMPLETE, f"Download is not complete ({t.progress * 100:.1f}%)"))
    if queued:
        reasons.append(Reason(ReasonCode.IN_ARR_QUEUE, "Still in the Sonarr/Radarr queue"))
    if arr_failed:
        reasons.append(
            Reason(ReasonCode.INSTANCE_UNAVAILABLE, "A Sonarr/Radarr instance could not be read; nothing is proven")
        )
    return ChildResult(ordered, dict(matched), reasons, blocked)


def parent_records(res: ChildResult) -> tuple[CrossSeedParent, ...]:
    out = []
    for p in res.parents:
        code = res.blocked.get(p.key, (p.headline, ""))[0]
        sup = p.superseded and p.key not in res.blocked
        out.append(
            CrossSeedParent(
                p.key, p.name, p.present, sup, p.superseded_at if sup else None, code, res.matched.get(p.key, 0)
            )
        )
    return tuple(out)


def proven_assessment(
    t: TorrentInfo, key: TorrentKey, res: ChildResult
) -> tuple[datetime, tuple[int, ...], tuple[MediaAssessment, ...], Reason]:
    """X5 fields of a proven cross-seed: latest parent superseded_at, union of instance ids and media."""
    at = max(p.superseded_at for p in res.parents if p.superseded_at is not None)
    ids = tuple(sorted({i for p in res.parents for i in p.instance_ids}))
    media: dict[MediaRef, MediaAssessment] = {}
    for p in res.parents:
        for m in p.media:
            media.setdefault(m.media, m)
    names = title_list([f"'{p.name}'" for p in res.parents])
    reason = Reason(
        ReasonCode.SUPERSEDED_CROSS_SEED,
        f"Cross-seed of {len(res.parents)} superseded torrent(s): {names}; the last was superseded {fmt_dt(at)}",
    )
    return (
        at,
        ids,
        tuple(media[k] for k in sorted(media, key=lambda r: (r.instance_id, r.media_type, r.media_id))),
        (reason),
    )


__all__ = [
    "CrossSeedIndex",
    "absent_torrent",
    "build_index",
    "examine",
    "media_keys",
    "parent_records",
    "proven_assessment",
]

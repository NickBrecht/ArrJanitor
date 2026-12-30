"""Safety rules (SPEC section 6.1, 6.2, 6.4): rule selection, exclusions, grace, seeding, shared data.

Unregistered torrents (SPEC 5.7) are decided in ``unregistered.py`` with the shared-data index of this module."""

from __future__ import annotations

import bisect
import math
import posixpath
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from arrjanitor.contracts.engine import (
    CandidateDecision,
    Reason,
    TorrentAssessment,
    TorrentKey,
    UnmetRule,
    UnmetUnit,
)
from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    ExclusionKind,
    Policy,
    ReasonCode,
    Rule,
    RuleAction,
    ScanSnapshot,
    SeedRequirement,
    TorrentInfo,
    UnreadClient,
    VanishedTorrent,
    normalize_hash,
    normalize_path,
    rare_limit,
    tracker_host,
)

from ._common import as_utc, fmt_dt, fmt_hours, fold_name, known_size, require_aware, torrent_files

# ------------------------------------------------------------------------------------------ trackers


def host_of(url: str) -> str | None:
    """Host used for rule matching: ``models.tracker_host`` (what the runner persists) without a trailing dot.

    "tracker.example.org." is the same host as "tracker.example.org"; not stripping it would let a torrent slip
    past its tracker rule to a possibly more lenient default rule. The URL is a secret: never put it in a message.
    """
    if not isinstance(url, str):
        return None
    return tracker_host(url)  # lowercased, trailing dot stripped (contract helper since f3ce896)


def pattern_matches(pattern: str, host: str) -> bool:
    p = pattern.strip().lower().rstrip(".")
    if not p:
        return False
    if p.startswith("*."):
        return host.endswith(p[1:])  # subdomains only
    return host == p or host.endswith("." + p)


def select_rule(policy_rules: Sequence[Rule], default: Rule, hosts: Sequence[str]) -> tuple[Rule, str | None]:
    """First enabled non-default rule (by priority, id) with a pattern matching any host wins."""
    for rule in policy_rules:
        for host in hosts:
            if any(pattern_matches(p, host) for p in rule.tracker_patterns):
                return rule, host
    return default, (hosts[0] if hosts else None)


def _rule_for(t: TorrentInfo, rules: Sequence[Rule], default: Rule) -> tuple[Rule, str | None]:
    hosts: list[str] = []
    for url in t.trackers:
        hh = host_of(url)
        if hh and hh not in hosts:
            hosts.append(hh)
    return select_rule(rules, default, hosts)


def seeding_met(t: TorrentInfo, policy: Policy, now: datetime) -> bool:
    """The seed time and ratio of the rule for ``t``'s tracker (6.8 W4, also for unregistered torrents)."""
    return _check_seed(_rule_for(t, *_ordered_rules(policy))[0], t, now).passed


def _ordered_rules(policy: Policy) -> tuple[list[Rule], Rule]:
    defaults = [r for r in policy.rules if r.is_default and r.enabled]
    if len(defaults) != 1:
        raise ValueError(f"policy must contain exactly one enabled default rule (found {len(defaults)})")
    others = sorted((r for r in policy.rules if r.enabled and not r.is_default), key=lambda r: (r.priority, r.id))
    for r in [*others, defaults[0]]:
        if r.action is RuleAction.TAG and not (r.action_tag or "").strip():
            raise ValueError(f"rule {r.id} has action 'tag' but no action_tag")
    return others, defaults[0]


# --------------------------------------------------------------------------------------- shared data


def _data_paths(t: TorrentInfo) -> set[str]:
    paths: set[str] = set()
    cp = normalize_path(t.content_path)
    if cp:
        paths.add(cp)
    if t.files:
        base = normalize_path(t.save_path) or ""
        for f in t.files:
            p = normalize_path(posixpath.join(base, f) if base else f)
            if p:
                paths.add(p)
    return paths


# F3: other clients usually see the same files under other mount points, so paths cannot be compared there.
# Torrents in different clients are also treated as sharing data when their torrent name + total size match, or
# when any file has the same base name and size (unknown size on either side counts as a match: protective).
# Tiny files (< 1 MiB, e.g. "RARBG.txt") and, when the size is unknown, typical extras are ignored so that
# boilerplate files do not make every torrent "shared"; a real cross-seed always shares its large files too.
_MIN_SIGNATURE_BYTES = 1 << 20
_EXTRA_EXTENSIONS = frozenset(
    {".txt", ".nfo", ".sfv", ".md5", ".jpg", ".jpeg", ".png", ".gif", ".url", ".exe", ".srr", ".nzb"}
)


def _signatures(t: TorrentInfo) -> list[tuple[str, int | None]]:
    out = []
    for name, raw_size in torrent_files(t):
        size = known_size(raw_size)  # 0 is unknown: it matches every size
        if size is not None and size < _MIN_SIGNATURE_BYTES:
            continue
        if size is None and posixpath.splitext(name)[1] in _EXTRA_EXTENSIONS:
            continue
        out.append((name, size))
    return out


class _NameIndex:
    """(torrent name, total size) -> torrent keys. An unknown size on either side matches any size (protective)."""

    def __init__(self) -> None:
        self._all: dict[str, set[TorrentKey]] = defaultdict(set)
        self._sized: dict[tuple[str, int | None], set[TorrentKey]] = defaultdict(set)  # None = size unknown

    def add(self, key: TorrentKey, t: TorrentInfo) -> None:
        name = fold_name(t.name)
        self._all[name].add(key)
        self._sized[(name, known_size(t.size_bytes))].add(key)

    def matches(self, t: TorrentInfo) -> set[TorrentKey]:
        name, size = fold_name(t.name), known_size(t.size_bytes)
        if size is None:
            return set(self._all.get(name, ()))
        return self._sized.get((name, size), set()) | self._sized.get((name, None), set())


class _FileIndex:
    """(base name, size) signatures -> torrent keys. Unknown size on either side matches any size (protective)."""

    def __init__(self) -> None:
        # file name -> keys (any size / unknown size), (file name, size) -> keys; queried per distinct signature set
        self.by_name: dict[str, set[TorrentKey]] = defaultdict(set)
        self.by_name_unsized: dict[str, set[TorrentKey]] = defaultdict(set)
        self.by_name_size: dict[tuple[str, int], set[TorrentKey]] = defaultdict(set)
        self._memo: dict[frozenset, frozenset[TorrentKey]] = {}

    def add(self, key: TorrentKey, sigs: frozenset[tuple[str, int | None]]) -> None:
        for name, size in sigs:
            self.by_name[name].add(key)
            if size is None:
                self.by_name_unsized[name].add(key)
            else:
                self.by_name_size[(name, size)].add(key)

    def matches(self, sigs: frozenset[tuple[str, int | None]]) -> frozenset[TorrentKey]:
        """Torrents with a file of the same base name and size (unknown size on either side matches). Memoised per
        signature set: cross-seeds and packs share one lookup, so the cost is index lookups plus the size of the
        answer, never a scan over all torrents."""
        found = self._memo.get(sigs)
        if found is None:
            acc: set[TorrentKey] = set()
            for name, size in sigs:
                if size is None:
                    acc |= self.by_name.get(name, set())
                else:
                    acc |= self.by_name_size.get((name, size), set())
                    acc |= self.by_name_unsized.get(name, set())
            found = self._memo[sigs] = frozenset(acc)
        return found


class _UnreadIndex:
    """SPEC 6.4b: last-seen torrents of clients not read in this run. Never candidates, only possible users of data,
    compared by the cross-client F3 rule of 6.4: content_path equal, torrent name + total size equal, or a file with
    the same base name and size (an unread torrent without a file list has only its file-less fallback)."""

    def __init__(self, unread: Sequence[UnreadClient]) -> None:
        self.clients: dict[int, UnreadClient] = {}
        self.content: dict[str, set[TorrentKey]] = defaultdict(set)
        self.by_torrent = _NameIndex()
        self.files = _FileIndex()
        for u in unread:
            self.clients.setdefault(u.client_id, u)
            for t in u.torrents:
                key = (u.client_id, normalize_hash(t.hash) or "")  # the unread client's id, never a live one
                cp = normalize_path(t.content_path)
                if cp:
                    self.content[cp].add(key)
                self.by_torrent.add(key, t)
                self.files.add(key, frozenset(_signatures(t)))

    def matches(self, t: TorrentInfo, sigs: frozenset[tuple[str, int | None]]) -> tuple[TorrentKey, ...]:
        found = self.by_torrent.matches(t)
        found |= self.files.matches(sigs)
        cp = normalize_path(t.content_path)
        if cp:
            found |= self.content.get(cp, set())
        return tuple(sorted(found))

    def text(self, keys: Sequence[TorrentKey]) -> str:
        per: dict[int, int] = defaultdict(int)
        for cid, _ in keys:
            per[cid] += 1
        parts = []
        for cid in sorted(per):
            u = self.clients[cid]
            seen = as_utc(u.last_seen_at).strftime("%Y-%m-%d") if u.last_seen_at is not None else "unknown"
            parts.append(f"{per[cid]} torrent(s) in {u.name} ({u.reason}, last seen {seen})")
        return "data may be used by " + " and ".join(parts)


def _ancestors_of(path: str) -> Iterator[str]:
    parent = posixpath.dirname(path)
    while parent and parent != path:
        yield parent
        path, parent = parent, posixpath.dirname(parent)


class _VanishedIndex:
    """SPEC 6.4c: torrents that left a client's list recently. Never candidates; one that may use the same data makes
    a data delete wait. Both rules of 6.4 apply: path overlap in the same client, and the cross-client rule (which
    also finds a linked copy in another directory of the same client)."""

    def __init__(
        self, vanished: Sequence[VanishedTorrent], clients: Mapping[int, str], listed: set[TorrentKey]
    ) -> None:
        self.by_key: dict[TorrentKey, VanishedTorrent] = {}
        self.client_names = clients
        per: dict[int, list[TorrentInfo]] = defaultdict(list)
        self.exact: dict[tuple[int, str], set[TorrentKey]] = defaultdict(set)
        self.under: dict[tuple[int, str], set[TorrentKey]] = defaultdict(set)
        for v in vanished:
            t = v.torrent
            key = (t.client_id, normalize_hash(t.hash) or "")
            if key in listed:  # it is back: judged as a listed torrent
                continue
            prev = self.by_key.get(key)
            if prev is None or as_utc(prev.hold_until) < as_utc(v.hold_until):
                self.by_key[key] = v
            per[t.client_id].append(t)
            for p in _data_paths(t):
                self.exact[(t.client_id, p)].add(key)
                for a in _ancestors_of(p):
                    self.under[(t.client_id, a)].add(key)
        self.files = _UnreadIndex([UnreadClient(c, "", "vanished", None, tuple(ts)) for c, ts in sorted(per.items())])

    def matches(
        self, key: TorrentKey, t: TorrentInfo, paths: set[str], sigs: frozenset[tuple[str, int | None]], now: datetime
    ) -> tuple[VanishedTorrent, ...]:
        if not self.by_key:
            return ()
        found = set(self.files.matches(t, sigs))
        for p in paths:
            found |= self.exact.get((key[0], p), set())
            found |= self.under.get((key[0], p), set())
            for a in _ancestors_of(p):
                found |= self.exact.get((key[0], a), set())
        hits = (self.by_key[k] for k in sorted(found))
        return tuple(v for v in hits if now < as_utc(v.hold_until))

    def reason(self, vs: Sequence[VanishedTorrent]) -> Reason:
        last = max(vs, key=lambda v: as_utc(v.hold_until))
        t = last.torrent
        client = self.client_names.get(t.client_id) or f"client {t.client_id}"
        more = f" (+{len(vs) - 1} more)" if len(vs) > 1 else ""
        return Reason(
            ReasonCode.VANISHED_SHARER,
            f"'{t.name}'{more} has the same data and left {client}'s list after {fmt_dt(last.last_seen_at)}; data is "
            f"deleted from {fmt_dt(last.hold_until)} on if it stays away",
        )


class _SharedDataIndex:
    """Finds torrents whose data overlaps: equal paths, or one path inside the other (SPEC 6.4).

    Protective superset of the spec: content_path and every save_path/file are all compared with each other,
    not only file-vs-file when both torrents list files.
    """

    def __init__(self, snapshot: ScanSnapshot) -> None:
        self.exact: dict[tuple[int, str], set[str]] = defaultdict(set)  # (client, path) -> hashes
        self.under: dict[tuple[int, str], set[str]] = defaultdict(set)  # (client, dir) -> hashes with data below
        self.content: dict[str, set[tuple[int, str]]] = defaultdict(set)  # content_path -> (client, hash)
        self.paths: dict[TorrentKey, set[str]] = {}
        self.torrents: dict[TorrentKey, TorrentInfo] = {}
        self.by_torrent = _NameIndex()
        self.files = _FileIndex()
        self._client_memo: dict[tuple, list[str]] = {}
        self.sigs: dict[TorrentKey, frozenset[tuple[str, int | None]]] = {}
        self._anc: dict[str, tuple[str, ...]] = {}
        self.multi_client = len({cs.client_id for cs in snapshot.clients}) > 1
        for cs in snapshot.clients:
            for t in cs.torrents:
                h = normalize_hash(t.hash) or ""
                key = (t.client_id, h)
                self.torrents.setdefault(key, t)
                ps = _data_paths(t)
                self.paths.setdefault(key, set()).update(ps)
                for p in ps:
                    self.exact[(t.client_id, p)].add(h)
                    for a in self._ancestors(p):
                        self.under[(t.client_id, a)].add(h)
                cp = normalize_path(t.content_path)
                if cp:
                    self.content[cp].add(key)
                # name/size index for every torrent: other clients (F3) and same-client linked copies (6.4)
                self.by_torrent.add(key, t)
                sigs = frozenset(_signatures(t))
                self.sigs.setdefault(key, sigs)  # the first listing wins, as for self.torrents
                self.files.add(key, sigs)
        self.unread = _UnreadIndex(snapshot.unread_clients)
        self.vanished = _VanishedIndex(
            snapshot.vanished, {cs.client_id: cs.name for cs in snapshot.clients}, set(self.torrents)
        )

    def _ancestors(self, path: str) -> tuple[str, ...]:
        """Ancestors of ``path``, nearest first; memoised per run (files of one torrent share directories)."""
        got = self._anc.get(path)
        if got is None:
            parent = posixpath.dirname(path)
            got = () if not parent or parent == path else (parent, *self._ancestors(parent))
            self._anc[path] = got
        return got

    def same_client(self, key: TorrentKey) -> set[str]:
        client, h = key
        found: set[str] = set()
        for p in self.paths.get(key, ()):
            found |= self.exact.get((client, p), set())
            found |= self.under.get((client, p), set())
            for a in self._ancestors(p):
                found |= self.exact.get((client, a), set())
        found.discard(h)
        return found

    def _file_matches(self, sigs: frozenset[tuple[str, int | None]]) -> frozenset[TorrentKey]:
        return self.files.matches(sigs)

    def unread_matches(self, key: TorrentKey) -> tuple[TorrentKey, ...]:
        """Torrents of clients not read in this run that may use ``key``'s data (SPEC 6.4b), sorted."""
        t = self.torrents.get(key)
        if t is None or not self.unread.clients:
            return ()
        return self.unread.matches(t, self.sigs[key])

    def vanished_matches(self, key: TorrentKey, now: datetime) -> tuple[VanishedTorrent, ...]:
        """Torrents that left a client's list recently and may use ``key``'s data (SPEC 6.4c), sorted by key."""
        t = self.torrents.get(key)
        if t is None:
            return ()
        return self.vanished.matches(key, t, self.paths[key], self.sigs[key], now)

    def _name_size_matches(self, key: TorrentKey) -> set[TorrentKey]:
        """Torrents in any client with the same torrent name + total size, or a matching file (F3 rules)."""
        t = self.torrents.get(key)
        if t is None:
            return set()
        found = self.by_torrent.matches(t)
        found |= self._file_matches(self.sigs[key])
        found.discard(key)
        return found

    def other_clients(self, key: TorrentKey) -> set[tuple[int, str]]:
        """Torrents in other clients with the same content_path, or the same name + size (F3)."""
        t = self.torrents.get(key)
        if t is None or not self.multi_client:
            return set()
        found = {k for k in self._name_size_matches(key) if k[0] != key[0]}
        cp = normalize_path(t.content_path)
        if cp:
            found |= {k for k in self.content.get(cp, ()) if k[0] != key[0]}
        return found

    def same_client_copies(self, key: TorrentKey, exclude: Sequence[str] = ()) -> tuple[str, ...]:
        """Sorted hashes in the SAME client with the same files by name + size (possibly in another directory): a
        possible link-based copy (cross-seed by symlink or hardlink), minus ``key`` itself and ``exclude`` (path
        overlaps, reported by same_client). The sorted per-client file-match list is memoised per signature set."""
        t = self.torrents.get(key)
        if t is None:
            return ()
        client, me = key
        sigs = self.sigs[key]
        ck = (client, sigs)
        memo = self._client_memo.get(ck)
        if memo is None:
            hs = sorted(h for cid, h in self._file_matches(sigs) if cid == client)
            memo = self._client_memo[ck] = (hs, frozenset(hs))
        base, base_set = memo
        drop = {me, *exclude} & base_set
        add = sorted(
            h for cid, h in self.by_torrent.matches(t)
            if cid == client and h not in base_set and h != me and h not in exclude
        )  # fmt: skip
        if not drop and not add:
            return tuple(base)
        out = [h for h in base if h not in drop] if drop else list(base)
        for h in add:
            bisect.insort(out, h)
        return tuple(out)


# ------------------------------------------------------------------------------------------- checks


@dataclass(frozen=True, slots=True)
class _Seed:
    passed: bool
    reasons: list[Reason]
    remaining_time: timedelta | None  # set when only seed time is missing and it is known
    unmet: tuple[UnmetRule, ...] = ()  # the failures as numbers (6.8)


def _seed_time(t: TorrentInfo, now: datetime) -> timedelta | None:
    if t.seeding_time is not None:
        return t.seeding_time if t.seeding_time >= timedelta(0) else None
    if t.completed_at is not None:
        return now - as_utc(t.completed_at)  # may be negative under clock skew: then it simply fails
    return None


def _ratio(t: TorrentInfo) -> float | None:
    r = t.ratio
    if r is None or not isinstance(r, int | float) or math.isnan(r) or r < 0:
        return None
    return float(r)


def _check_seed(rule: Rule, t: TorrentInfo, now: datetime) -> _Seed:
    results: list[tuple[str, bool, Reason | None]] = []  # (kind, ok, failure reason)
    unmet: list[UnmetRule] = []
    remaining: timedelta | None = None
    if rule.min_seed_time is not None:
        st = _seed_time(t, now)
        need = rule.min_seed_time
        if st is None:
            results.append(("time", False, Reason(ReasonCode.SEED_DATA_UNKNOWN, "Seed time is unknown")))
            unmet.append(UnmetRule(ReasonCode.SEED_DATA_UNKNOWN, UnmetUnit.SECONDS, None, need.total_seconds()))
        elif st >= need:
            results.append(("time", True, None))
        else:
            remaining = need - st
            unmet.append(
                UnmetRule(
                    ReasonCode.SEED_TIME_NOT_MET,
                    UnmetUnit.SECONDS,
                    max(0.0, st.total_seconds()),
                    need.total_seconds(),
                    now + remaining,
                )
            )
            results.append(
                (
                    "time",
                    False,
                    Reason(
                        ReasonCode.SEED_TIME_NOT_MET,
                        f"Seeded {fmt_hours(st.total_seconds())} of the required {fmt_hours(need.total_seconds())}",
                    ),
                )
            )
    if rule.min_ratio is not None:
        r = _ratio(t)
        if r is None:
            results.append(("ratio", False, Reason(ReasonCode.SEED_DATA_UNKNOWN, "Ratio is unknown")))
            unmet.append(UnmetRule(ReasonCode.SEED_DATA_UNKNOWN, UnmetUnit.RATIO, None, rule.min_ratio))
        elif r >= rule.min_ratio:
            results.append(("ratio", True, None))
        else:
            msg = f"Ratio {r:.2f} is below the required {rule.min_ratio:g}"
            results.append(("ratio", False, Reason(ReasonCode.RATIO_NOT_MET, msg)))
            unmet.append(UnmetRule(ReasonCode.RATIO_NOT_MET, UnmetUnit.RATIO, r, rule.min_ratio))
    if not results:
        return _Seed(True, [], None)
    oks = [ok for _, ok, _ in results]
    passed = all(oks) if rule.seed_requirement is SeedRequirement.ALL else any(oks)
    if passed:
        return _Seed(True, [], None)
    failures = [r for _, ok, r in results if not ok and r is not None]
    if rule.seed_requirement is SeedRequirement.ALL:
        only_time_missing = all(kind == "time" for kind, ok, _ in results if not ok)
    else:
        only_time_missing = True  # ANY: meeting the time threshold alone is enough
    return _Seed(False, failures, remaining if only_time_missing else None, tuple(unmet))


def _label_excluded(t: TorrentInfo, labels: set[str]) -> str | None:
    values = [t.category, *t.tags]
    for v in values:
        if v is not None and v.strip().lower() in labels:
            return v.strip()
    return None


@dataclass(slots=True)
class _Own:
    """Everything a decision needs except the shared-data outcome (SPEC 6.1-6.3 plus the sharing facts)."""

    a: TorrentAssessment
    t: TorrentInfo
    rule: Rule
    tracker: str | None
    keep: list[Reason]
    wait: list[Reason]
    info: list[Reason]
    seed: _Seed
    grace_end: datetime | None
    same: list[str]
    other: list[TorrentKey]
    linked: tuple[str, ...]
    has_path: bool
    now: datetime
    unread: tuple[TorrentKey, ...] = ()  # torrents of unread clients that may use this data (6.4b)
    unread_text: str = ""
    vanished: tuple[VanishedTorrent, ...] = ()  # torrents that left the list and may use this data (6.4c)
    unmet: tuple[UnmetRule, ...] = ()  # 6.8: waiting rules a forced removal overrides
    returned: bool = False  # came back in this very scan (6.6)

    @property
    def deletes_alone(self) -> bool:
        """Its data may be deleted at all: no unusable file list (4.4 step 8), no possible user in an unread client
        (6.4b). Otherwise it is never part of a data group that deletes as a whole."""
        return not self.t.file_list_problem and not self.unread

    @property
    def hold_end(self) -> datetime | None:
        return max((as_utc(v.hold_until) for v in self.vanished), default=None)

    @property
    def eligible_at(self) -> datetime | None:
        if not self.wait:
            return self.grace_end
        if self.tracker is None:  # 6.1: no rule can be chosen
            return None
        at: datetime | None = self.grace_end
        if self.seed.reasons:
            seed_end = None if self.seed.remaining_time is None else self.now + self.seed.remaining_time
            at = None if seed_end is None else max(d for d in (self.grace_end, seed_end) if d is not None)
        return at


def _not_before(at: datetime | None, end: datetime | None) -> datetime | None:
    """``at``, but no earlier than ``end``; an unknown time stays unknown."""
    return at if at is None or end is None else max(at, end)


@dataclass(frozen=True, slots=True)
class _Group:
    """SPEC 5.6 X9 outcome for one candidate. ``whole``: every member qualifies, data deleted together."""

    members: tuple[TorrentKey, ...]
    whole: bool
    waiting_for: tuple[TorrentKey, ...] = ()  # members not yet eligible by their own rules (whole groups only)
    eligible_at: datetime | None = None


def _own(
    a: TorrentAssessment,
    t: TorrentInfo,
    policy: Policy,
    rules: list[Rule],
    default: Rule,
    shared: _SharedDataIndex,
    now: datetime,
    reappeared: Mapping[TorrentKey, datetime],
) -> _Own:
    rule, tracker = _rule_for(t, rules, default)
    rule_note = f"rule '{rule.name}'"

    keep = _exclusions(a.key, t, policy)
    wait: list[Reason] = []
    if tracker is None:  # 6.1: the default rule is only shown; a stricter tracker rule may apply
        wait.append(
            Reason(
                ReasonCode.NO_TRACKER_HOST,
                "The client reports no tracker for this torrent, so no tracker rule can be chosen. It is never removed "
                "automatically: remove it by hand in the client, or exclude it.",
            )
        )

    # 2. grace, counted from superseded_at, or from the reappearance if that is later (6.6)
    superseded_at = as_utc(a.superseded_at) if a.superseded_at else None
    back = reappeared.get(a.key)
    start = superseded_at if superseded_at is None or back is None else max(superseded_at, back)
    grace_end = start + rule.grace if start else None
    unmet: tuple[UnmetRule, ...] = ()
    if grace_end is None or now < grace_end:
        when = fmt_dt(grace_end) if grace_end else "unknown"
        wait.append(Reason(ReasonCode.GRACE_NOT_ELAPSED, f"Grace period of {rule_note} ends {when}"))
        age = max(0.0, (now - start).total_seconds()) if start else None
        unmet = (
            UnmetRule(ReasonCode.GRACE_NOT_ELAPSED, UnmetUnit.SECONDS, age, rule.grace.total_seconds(), grace_end),
        )
    elif back is not None and now <= back:
        wait.append(_BACK_NOW)

    # 3. seeding
    seed = _check_seed(rule, t, now)
    wait.extend(seed.reasons)

    same = sorted(shared.same_client(a.key))
    other = sorted(shared.other_clients(a.key))
    linked = shared.same_client_copies(a.key, exclude=same)
    has_path = bool(normalize_path(t.content_path))
    unread = shared.unread_matches(a.key)
    text = shared.unread.text(unread) if unread else ""
    gone = shared.vanished_matches(a.key, now)
    return _Own(
        a, t, rule, tracker, keep, wait, [], seed, grace_end, same, other, linked, has_path, now, unread, text, gone,
        seed.unmet + unmet, back is not None and now <= back,
    )  # fmt: skip


# 6.8 W1: what a forced removal overrides. Everything else that keeps a torrent or makes it wait blocks it, except the
# wait for the rest of its data group, which the owner settles in the request (W5).
_OVERRIDABLE = frozenset(
    {
        ReasonCode.SEED_TIME_NOT_MET,
        ReasonCode.RATIO_NOT_MET,
        ReasonCode.SEED_DATA_UNKNOWN,
        ReasonCode.GRACE_NOT_ELAPSED,
        ReasonCode.UNREGISTERED_NOT_PERSISTENT,
        ReasonCode.UNREGISTERED_TRACKER_HOLD,
        ReasonCode.UNREGISTERED_STILL_LISTED,
        ReasonCode.GROUP_WAITING,
    }
)


def force_blockers(keep: Sequence[Reason], wait: Sequence[Reason], returned: bool) -> tuple[Reason, ...]:
    out = [*keep, *(r for r in wait if r.code not in _OVERRIDABLE)]
    if returned:
        out.append(_BACK_NOW)
    return tuple(out)


_BACK_NOW = Reason(ReasonCode.GRACE_NOT_ELAPSED, "The torrent came back in this scan; needs one more scan")


def _exclusions(key: TorrentKey, t: TorrentInfo, policy: Policy) -> list[Reason]:
    keep: list[Reason] = []
    labels = {e.value.strip().lower() for e in policy.exclusions if e.kind is ExclusionKind.LABEL and e.value.strip()}
    hashes = {normalize_hash(e.value) for e in policy.exclusions if e.kind is ExclusionKind.HASH}
    hit = _label_excluded(t, labels)
    if hit is not None:
        keep.append(Reason(ReasonCode.EXCLUDED_LABEL, f"Excluded by label '{hit}'"))
    if key[1] in hashes:
        keep.append(Reason(ReasonCode.EXCLUDED_HASH, "This torrent is excluded"))
    return keep


_REMOVALS = (RuleAction.REMOVE_WITH_DATA, RuleAction.REMOVE_KEEP_DATA)


def unaccounted_reason(a: TorrentAssessment) -> Reason:
    return Reason(
        ReasonCode.UNACCOUNTED_FILES,
        f"{a.unaccounted_files} video file(s) in this torrent match no recorded import; check them before you approve",
    )


def _rare_reason(seeders: int | None, limit: int) -> Reason:
    if seeders is None:
        text = "The client does not know how many seeders there are; without a number it counts as rare"
        return Reason(ReasonCode.SEEDERS_UNKNOWN, text)
    who = "1 seeder" if seeders == 1 else f"{seeders} seeders"
    return Reason(ReasonCode.RARE_TORRENT, f"{who} including you; rare at {limit} or fewer")


def _finish(o: _Own, policy: Policy, group: _Group | None, shared: _SharedDataIndex) -> CandidateDecision:
    """Shared data (6.4, or the X9 group outcome) and the final status."""
    a, t, rule, same, other, linked = o.a, o.t, o.rule, o.same, o.other, o.linked
    keep, wait, info = list(o.keep), list(o.wait), list(o.info)
    rule_note = f"rule '{rule.name}'"
    action = rule.action
    hardlinks = policy.cross_seeds_use_hardlinks is True
    whole = group is not None and group.whole

    if not whole:
        # 4. shared data
        if same or other or not o.has_path:
            parts = []
            if same:
                parts.append(f"{len(same)} other torrent(s) in this client")
            if other:
                parts.append(f"{len(other)} torrent(s) in other clients (same path, or same name and size)")
            what = " and ".join(parts) if parts else "an unknown data path"
            if policy.cross_seed_policy is CrossSeedPolicy.SKIP and (same or other):
                keep.append(
                    Reason(ReasonCode.CROSS_SEED_SKIPPED, f"Shares data with {what}; cross-seed policy is skip")
                )
            elif action is RuleAction.REMOVE_WITH_DATA:
                action = RuleAction.REMOVE_KEEP_DATA
                info.append(
                    Reason(
                        ReasonCode.CROSS_SEED_DATA_KEPT, f"Shares data with {what}: the torrent is removed, data kept"
                    )
                )

        # 4b. possible link-based copies in the same client (another directory, same files by name + size).
        # Symlink cross-seeds point into this torrent's data, so deleting it breaks them; hardlinks/copies are
        # independent. We cannot see link types, so the default is protective; the owner may declare "hardlinks
        # or copies" (Policy.cross_seeds_use_hardlinks; only literal True counts).
        if linked and not hardlinks:
            msg = (
                f"{len(linked)} other torrent(s) in this client have the same files in another directory; if they "
                "were linked with symlinks, deleting this data would break them"
            )
            if policy.cross_seed_policy is CrossSeedPolicy.SKIP:
                keep.append(Reason(ReasonCode.POSSIBLE_LINKED_COPY, f"{msg}; cross-seed policy is skip"))
            elif action is RuleAction.REMOVE_WITH_DATA:
                action = RuleAction.REMOVE_KEEP_DATA
                info.append(Reason(ReasonCode.POSSIBLE_LINKED_COPY, f"{msg}: the torrent is removed, data kept"))

    # 4c/4d apply to every decision whose rule deletes data (also when 4/4b already keep it, so the reason shows).
    # 4c. unusable file list (4.4 step 8): which files it holds is unknown, so its own data is never deleted
    skip = policy.cross_seed_policy is CrossSeedPolicy.SKIP
    deleting = rule.action is RuleAction.REMOVE_WITH_DATA and not keep
    if t.file_list_problem and deleting:
        msg = f"the client gave no usable file list: {t.file_list_problem}"
        if skip:
            keep.append(Reason(ReasonCode.FILE_LIST_UNUSABLE, f"{msg}; cross-seed policy is skip"))
        else:
            action = RuleAction.REMOVE_KEEP_DATA
            info.append(Reason(ReasonCode.FILE_LIST_UNUSABLE, msg))

    # 4d. clients not read in this run (6.4b): their last-seen torrents may use this data (cross-client F3 rule)
    unread: tuple[TorrentKey, ...] = ()
    if o.unread and deleting:
        unread = o.unread
        msg = o.unread_text
        if skip:
            keep.append(Reason(ReasonCode.UNREAD_CLIENT_DATA_KEPT, f"{msg}; cross-seed policy is skip"))
        else:
            action = RuleAction.REMOVE_KEEP_DATA
            info.append(Reason(ReasonCode.UNREAD_CLIENT_DATA_KEPT, f"{msg}; removed without data"))

    # 5.8: files that were never imported may be the only copy, so the owner is asked in every mode
    ask = a.unaccounted_files > 0 and action in _REMOVALS and not keep
    if ask:
        info.append(unaccounted_reason(a))
    # 6.9: every removal costs the swarm a seeder, with or without the data
    limit = rare_limit(rule, policy) if action in _REMOVALS and not keep else None
    seeders = t.seeders if t.seeders is not None and t.seeders >= 0 else None
    rare = limit is not None and (seeders is None or seeders <= limit)
    if rare and limit is not None:
        info.append(_rare_reason(seeders, limit))
        ask = True

    delete_data = action is RuleAction.REMOVE_WITH_DATA
    # 4e. torrents that left the list recently (6.4c) may still use this data: wait until that is settled
    held = o.vanished if delete_data and not keep else ()
    if held:
        wait.append(shared.vanished.reason(held))
    reclaimable = t.size_bytes if delete_data else 0
    space_note = ""
    if delete_data and linked and (hardlinks or not whole):
        # declared hardlinks: deleting is safe, but the other copy keeps the blocks in use
        space_note = (
            f"; may not free space: {len(linked)} other torrent(s) in this client have the same files (hardlinks "
            "keep the data on disk)"
        )
    if whole and group is not None:
        n = len(group.members)
        if not keep and not wait and group.waiting_for:
            wait.append(
                Reason(
                    ReasonCode.GROUP_WAITING,
                    f"Waiting for {len(group.waiting_for)} torrent(s) with the same data to meet their own rules, "
                    "so the data can be deleted together",
                )
            )
        space_note += f"; removed together with {n} torrent(s) that share its data"
    extra = {
        "possible_linked_copies": linked,
        "reclaimable_uncertain": bool(delete_data and linked and (hardlinks or not whole)),
        "data_group": group.members if group is not None else (),
        "group_waiting_for": group.waiting_for if whole and group is not None else (),
        "shares_data_with_unread": unread,
        "shares_data_with_vanished": _keys_of(held),
        "requires_approval": ask,
        "seeders": seeders,
        "rare": rare,
    }
    described = {"unmet": o.unmet, "force_blockers": force_blockers(keep, wait, o.returned)}
    described["hit_and_run"] = not o.seed.passed

    tag = rule.action_tag.strip() if action is RuleAction.TAG and rule.action_tag else None
    others = tuple(other)
    if keep:
        return CandidateDecision(
            a, DecisionStatus.KEEP, rule.id, rule.name, o.tracker, None, False, tuple(same), 0, None,
            tuple(keep + wait + info), None, others, **{**extra, "reclaimable_uncertain": False}, **described,
        )  # fmt: skip
    if wait:
        eligible_at = o.eligible_at
        if whole and group is not None and group.waiting_for:
            eligible_at = group.eligible_at
        if held:
            eligible_at = _not_before(eligible_at, o.hold_end)
        return CandidateDecision(
            a, DecisionStatus.WAITING, rule.id, rule.name, o.tracker, action, delete_data, tuple(same), reclaimable,
            eligible_at, tuple(wait + info), tag, others, **extra, **described,
        )  # fmt: skip
    eligible = Reason(
        ReasonCode.ELIGIBLE, f"All safety checks of {rule_note} passed; action: {action.value}{space_note}"
    )
    return CandidateDecision(
        a, DecisionStatus.ELIGIBLE, rule.id, rule.name, o.tracker, action, delete_data, tuple(same), reclaimable,
        o.grace_end, (eligible, *info), tag, others, **extra,
    )  # fmt: skip


def _keys_of(vs: Sequence[VanishedTorrent]) -> tuple[TorrentKey, ...]:
    return tuple((v.torrent.client_id, normalize_hash(v.torrent.hash) or "") for v in vs)


def _missing(a: TorrentAssessment, default: Rule) -> CandidateDecision:
    """Superseded assessment without a torrent in the snapshot: nothing to judge, keep."""
    why = (Reason(ReasonCode.SEED_DATA_UNKNOWN, "Torrent is not in the client snapshot"),)
    return CandidateDecision(
        a, DecisionStatus.KEEP, default.id, default.name, None, None, False, (), 0, None, why, force_blockers=why,
    )  # fmt: skip


def _neighbours(
    shared: _SharedDataIndex, key: TorrentKey, hardlinks: bool, own: _Own | None = None
) -> Iterator[TorrentKey]:
    """Torrents whose data overlaps ``key``'s (6.4 path or F3) or may be linked to it (unless hardlinks), lazily.
    Candidates reuse the facts computed for their own decision."""
    if own is not None:
        same, other, linked = own.same, own.other, own.linked
    else:
        same = sorted(shared.same_client(key))
        other = sorted(shared.other_clients(key))
        linked = shared.same_client_copies(key, exclude=same)
    for x in same:
        yield (key[0], x)
    yield from other
    if not hardlinks:
        for x in linked:
            yield (key[0], x)


def _groups(owns: dict[TorrentKey, _Own], shared: _SharedDataIndex, policy: Policy) -> dict[TorrentKey, _Group]:
    """SPEC 5.6 X9: data groups. A group is the connected set of torrents linked by shared or possibly linked data;
    it is removed with data as a whole only if every member is a candidate (superseded, not excluded) whose own
    rule deletes data and whose data path is known. Otherwise every candidate in it falls back to 6.4; its group
    then lists its direct sharers (the members that block the data delete).

    Cost: each torrent's neighbours are walked at most once, and the walk stops at the first torrent that does not
    qualify, so a component that cannot be removed as a whole costs little more than finding one blocker."""
    hardlinks = policy.cross_seeds_use_hardlinks is True

    def qualifies(k: TorrentKey) -> bool:
        o = owns.get(k)
        return (
            o is not None
            and not o.keep
            and o.rule.action is RuleAction.REMOVE_WITH_DATA
            and o.has_path
            and o.deletes_alone
        )

    out: dict[TorrentKey, _Group] = {}
    done: set[TorrentKey] = set()
    for start in sorted(owns):
        if start in done or not qualifies(start):
            continue
        seen = {start}
        queue = [start]
        whole = True
        edges = False
        while queue and whole:
            k = queue.pop()
            for n in _neighbours(shared, k, hardlinks, owns.get(k)):
                if n == k:
                    continue
                edges = True
                if n in seen:
                    continue
                if not qualifies(n):
                    whole = False
                    break
                seen.add(n)
                queue.append(n)
        done |= seen  # one component: if it is not whole, none of its members can delete data together
        if not whole or not edges:
            continue
        ordered = sorted(seen)
        waiting = [k for k in ordered if owns[k].wait or owns[k].vanished]
        ats = [_not_before(owns[k].eligible_at, owns[k].hold_end) for k in seen]
        at = None if any(x is None for x in ats) else max(x for x in ats if x is not None)
        for i, k in enumerate(ordered):
            members = (*ordered[:i], *ordered[i + 1 :])
            out[k] = _Group(members, True, tuple(x for x in waiting if x != k), at)
    for k, o in owns.items():  # not removable as a whole: the direct sharers block the data delete
        if k not in out:
            members = [(k[0], x) for x in o.same]
            members += o.other
            if not hardlinks:
                members += [(k[0], x) for x in o.linked]
            if members:
                # disjoint sorted runs (same, other clients, linked): sorting is near-linear
                out[k] = _Group(tuple(sorted(members)), False)
    return out


def evaluate(
    assessments: Sequence[TorrentAssessment],
    snapshot: ScanSnapshot,
    policy: Policy,
    now: datetime,
) -> list[CandidateDecision]:
    """Safety rules, SPEC section 6, for assessments that are superseded or unregistered (5.7). Sorted by key."""
    from .unregistered import UnregisteredRules, merge  # here: that module builds on this one

    now = require_aware(now, "now")
    rules, default = _ordered_rules(policy)
    shared = _SharedDataIndex(snapshot)
    reappeared = {(cid, normalize_hash(h) or ""): as_utc(at) for (cid, h), at in snapshot.reappeared.items()}
    out: dict[TorrentKey, CandidateDecision] = {}
    owns: dict[TorrentKey, _Own] = {}
    for a in assessments:
        if not a.superseded or a.key in out or a.key in owns:
            continue
        t = shared.torrents.get(a.key)
        if t is None:
            out[a.key] = _missing(a, default)
        else:
            owns[a.key] = _own(a, t, policy, rules, default, shared, now, reappeared)
    # SPEC 5.6 X9; without clean_cross_seeds there are no groups and 6.4 alone decides (rc.1)
    groups = _groups(owns, shared, policy) if policy.clean_cross_seeds is True else {}
    for k, o in owns.items():
        out[k] = _finish(o, policy, groups.get(k), shared)
    if snapshot.unregistered is not None:  # SPEC 5.7; None = off
        marked = [a for a in assessments if a.unregistered is not None]
        if marked:
            decide = UnregisteredRules(snapshot, policy, shared, now, reappeared)
            done: set[TorrentKey] = set()
            for a in marked:
                if a.key not in done:
                    done.add(a.key)
                    out[a.key] = merge(out.get(a.key), decide(a))
    return [out[k] for k in sorted(out)]


__all__ = ["evaluate", "host_of", "pattern_matches", "select_rule"]

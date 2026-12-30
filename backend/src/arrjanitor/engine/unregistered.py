"""Unregistered torrents (SPEC 5.7 U4-U9): decisions for torrents that their tracker has deleted.

Every such decision needs the owner's approval, in every mode. The data is deleted by default only when an arr
grabbed and imported the torrent, every item it fed was replaced, and nothing that we can see uses the data.
"""

from __future__ import annotations

import dataclasses
import posixpath
from datetime import datetime, timedelta

from arrjanitor.contracts.engine import (
    AutoRemoval,
    CandidateDecision,
    Reason,
    TorrentAssessment,
    TorrentKey,
    TrackerHold,
    UnmetRule,
    UnmetUnit,
)
from arrjanitor.contracts.models import (
    CandidateKind,
    CrossSeedPolicy,
    DataChoice,
    DecisionStatus,
    MediaStatus,
    Policy,
    ReasonCode,
    RuleAction,
    ScanSnapshot,
    TorrentInfo,
    TrackerClass,
    apply_path_mappings,
    normalize_hash,
    normalize_path,
)
from arrjanitor.contracts.prowlarr import ListingCause, ListingCheck, ListingVerdict

from ._common import as_utc, fmt_dt, fmt_hours, fold_name, known_size, noun, torrent_files
from .evaluate import (
    _BACK_NOW,
    _REMOVALS,
    _ancestors_of,
    _exclusions,
    _keys_of,
    _not_before,
    _SharedDataIndex,
    force_blockers,
    seeding_met,
    unaccounted_reason,
)
from .trackers import classify_trackers, holds_from, tracker_health, watch_of, watches_by_key

_MIN_MEDIA_BYTES = 1 << 20  # smaller files say nothing about whose data it is (6.4)

_APPENDED = frozenset(
    {
        ReasonCode.UNREGISTERED,
        ReasonCode.UNREGISTERED_NOT_PERSISTENT,
        ReasonCode.UNREGISTERED_TRACKER_HOLD,
        ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY,
        ReasonCode.UNREGISTERED_OTHER_TRACKERS,
        ReasonCode.UNREGISTERED_NOT_CONFIRMED,
        ReasonCode.UNREGISTERED_STILL_LISTED,
    }
)
_UNPROVEN = _APPENDED - {ReasonCode.UNREGISTERED}  # the tracker may still have the torrent
_HOLDS = (ReasonCode.UNREGISTERED_TRACKER_HOLD, ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY)

LISTING_VALID = timedelta(days=7)  # 5.9 P5: how long an answer of the tracker's site counts
CONFIRM_APART = timedelta(hours=24)  # 5.10: the site may only be a copy that lags behind
MIN_OTHERS = 5  # 5.10: other torrents of the tracker that work now

_NO_ANSWER_TEXT = {
    ListingCause.INDEXER_DOWN: "its indexer did not answer",
    ListingCause.FAILED: "Prowlarr did not answer",
    ListingCause.LIMIT: "the search limit is reached",
    ListingCause.CUT_OFF: "there were too many results to see all of them",
    ListingCause.EMPTY: "it showed nothing for this title",
    ListingCause.CONTROL_FAILED: "a torrent that is certainly there was not found either",
    ListingCause.NO_CONTROL: "there is no working torrent of this tracker to test the search with",
    ListingCause.NO_TITLE: "the name of the torrent has no title to search for",
    ListingCause.NO_INDEXER: "this tracker is not linked to an indexer",
}


class _LibraryUse:
    """Files the arrs and the media servers use now, whatever history says about where they came from. Catches what
    the per-torrent facts cannot: a library that points into the download folder, and the same release (same size)
    being current again through another download."""

    def __init__(self, snapshot: ScanSnapshot) -> None:
        self.paths: dict[str, str] = {}  # path in use, or a directory above one -> who uses it
        self.sizes: dict[int, str] = {}  # size of an arr's current file -> title
        self.unsized_names: dict[str, str] = {}  # base name of a media-server file without a known size
        for s in snapshot.arr:
            for item in s.library.values():
                f = item.current_file
                if f is None:
                    continue
                self._add(normalize_path(f.path), f"{s.name} uses a file in this torrent's data for {item.title}")
                if isinstance(f.size_bytes, int) and f.size_bytes >= _MIN_MEDIA_BYTES:
                    self.sizes.setdefault(f.size_bytes, item.title)
        for m in snapshot.media_servers:
            for mf in m.files:
                raw = normalize_path(mf.path)
                if not raw:
                    continue
                who = f"{m.name} lists a file in this torrent's data ({mf.item_title})"
                self._add(raw, who)
                self._add(apply_path_mappings(raw, m.path_mappings), who)
                if mf.size_bytes is None:
                    self.unsized_names.setdefault(fold_name(posixpath.basename(raw)), who)

    def _add(self, path: str | None, who: str) -> None:
        if path:
            self.paths.setdefault(path, who)
            for a in _ancestors_of(path):
                if a in self.paths:
                    break
                self.paths[a] = who

    def of(self, t: TorrentInfo, paths: set[str], sigs: frozenset[tuple[str, int | None]]) -> str | None:
        """Why the data is in use, or None."""
        empty = {name for name, size in torrent_files(t) if size == 0} if known_size(t.size_bytes) else set()
        for p in sorted(paths):
            if p in self.paths:
                return self.paths[p]
        for name, size in sorted(sigs, key=lambda x: (x[0], x[1] or 0)):
            if size is None and name in empty:  # a listed file that really is empty
                continue
            if size is None:
                return "the client does not say how large one of its files is, so its use cannot be ruled out"
            if size in self.sizes:
                return f"the library file of {self.sizes[size]} has the same size: the same release is in use"
            if name in self.unsized_names:
                return self.unsized_names[name]
        return None


class UnregisteredRules:
    """Decision for one unregistered torrent; the per-run facts (guard, library use) are built once."""

    def __init__(
        self,
        snapshot: ScanSnapshot,
        policy: Policy,
        shared: _SharedDataIndex,
        now: datetime,
        reappeared: dict[TorrentKey, datetime],
    ) -> None:
        assert snapshot.unregistered is not None
        self.input = snapshot.unregistered
        self.policy, self.shared, self.now, self.reappeared = policy, shared, now, reappeared
        self.observations = {o.key: o for o in classify_trackers(snapshot, self.input.marks)}
        self.holds = holds_from(snapshot, list(self.observations.values()), now)
        self.health = {h.host: h for h in tracker_health(list(self.observations.values()), snapshot)}
        self.held = {h.host: frozenset(h.keys) for h in self.holds}
        self.watches = watches_by_key(snapshot)
        self.choices = {(cid, normalize_hash(h) or ""): v for (cid, h), v in self.input.delete_choices.items()}
        self.queued = {normalize_hash(x) for s in snapshot.arr for x in s.queue_download_ids}
        self.use = _LibraryUse(snapshot)
        self.failed = [f.name for f in snapshot.failures]
        self.failed += [m.name for m in snapshot.media_servers if not m.files]  # empty listing = not read (R11)
        self.has_server = bool(snapshot.media_servers)
        self.listings = {(cid, normalize_hash(h) or ""): v for (cid, h), v in self.input.listings.items()}

    def __call__(self, a: TorrentAssessment) -> CandidateDecision:
        ua = a.unregistered
        assert ua is not None
        t = self.shared.torrents.get(a.key)
        if t is None:
            gone_reason = Reason(ReasonCode.SEED_DATA_UNKNOWN, "Torrent is not in the client snapshot")
            return self._decision(a, DecisionStatus.KEEP, None, [gone_reason])
        same = tuple(sorted(self.shared.same_client(a.key)))
        other = tuple(sorted(self.shared.other_clients(a.key)))
        linked = self.shared.same_client_copies(a.key, exclude=same)
        unread = self.shared.unread_matches(a.key)
        keep = _exclusions(a.key, t, self.policy) + self._skip(t, same, other, linked, unread)
        wait, eligible_at = self._waits(a)
        checks = self._checks(a.key)
        listing = self._listing_reason(checks)
        if listing is not None and listing.code is ReasonCode.UNREGISTERED_STILL_LISTED:
            wait.insert(0, listing)
            eligible_at = None  # nobody knows when tracker and site will agree

        choice, why = self._data_choice(a, t, same, other, linked, unread)
        delete = choice is DataChoice.DELETE
        chosen = self.choices.get(a.key)
        if choice is not DataChoice.KEEP_REQUIRED and isinstance(chosen, bool):
            if delete and not chosen:
                why = "you chose to keep it"
            delete = chosen
        gone = self.shared.vanished_matches(a.key, self.now) if delete and not keep else ()
        if gone:
            wait.append(self.shared.vanished.reason(gone))
            eligible_at = _not_before(eligible_at, max(as_utc(v.hold_until) for v in gone))

        said = f'"{ua.message}"' if ua.message else "that it does not have this torrent"
        who = ua.host or "The tracker"
        info = [Reason(ReasonCode.UNREGISTERED, f"{who} says {said} since {fmt_dt(ua.since)} ({ua.scans} scan(s))")]
        unchecked = "" if self.has_server else "; no media server is configured, so none was checked"
        if not delete:
            note = "" if choice is DataChoice.KEEP_REQUIRED else unchecked
            info.append(Reason(ReasonCode.UNREGISTERED_DATA_KEPT, f"The data is kept: {why}{note}"))
        if a.unaccounted_files and choice is DataChoice.KEEP:
            info.append(unaccounted_reason(a))
        if listing is not None and listing not in wait:
            info.append(listing)
        facts = {
            "seeders": t.seeders if t.seeders is not None and t.seeders >= 0 else None,
            "shares_data_with": same,
            "shares_data_with_other_clients": other,
            "possible_linked_copies": linked,
            "shares_data_with_unread": unread,
            "shares_data_with_vanished": _keys_of(gone),
        }
        if self.input.auto_show is True:
            facts["auto_removal"] = self._auto(a, choice, checks, keep + wait)
        if keep or wait:  # 6.8: described only, decides nothing
            back = self.reappeared.get(a.key)
            facts["unmet"] = self._unmet(a.key, wait)
            unproven = any(r.code in _UNPROVEN for r in wait)
            facts["hit_and_run"] = unproven and not seeding_met(t, self.policy, self.now)
            facts["force_blockers"] = force_blockers(keep, wait, back is not None and self.now <= back)
        if keep:
            return self._decision(a, DecisionStatus.KEEP, choice, keep + wait + info, **facts)
        action = RuleAction.REMOVE_WITH_DATA if delete else RuleAction.REMOVE_KEEP_DATA
        facts |= {
            "action": action,
            "delete_data": delete,
            "reclaimable_bytes": t.size_bytes if delete else 0,
            "eligible_at": eligible_at,
        }
        if wait:
            return self._decision(a, DecisionStatus.WAITING, choice, wait + info, **facts)
        head = Reason(
            ReasonCode.ELIGIBLE,
            f"Can be removed once you approve it; action: {action.value}{unchecked if delete else ''}",
        )
        return self._decision(a, DecisionStatus.ELIGIBLE, choice, [head, *info], **facts)

    def _decision(
        self, a: TorrentAssessment, status: DecisionStatus, choice: DataChoice | None, reasons: list[Reason], **facts
    ) -> CandidateDecision:
        values = {
            "action": None, "delete_data": False, "shares_data_with": (), "reclaimable_bytes": 0, "eligible_at": None,
        }  # fmt: skip
        host = a.unregistered.host if a.unregistered is not None else None
        return CandidateDecision(
            assessment=a, status=status, rule_id=None, rule_name=None, tracker_host=host, reasons=tuple(reasons),
            kind=CandidateKind.UNREGISTERED, requires_approval=True, data_choice=choice, **(values | facts),
        )  # fmt: skip

    def _unmet(self, key: TorrentKey, wait: list[Reason]) -> tuple[UnmetRule, ...]:
        """6.8: the waiting rules that a forced removal overrides, with their numbers."""
        codes = {r.code for r in wait}
        w = watch_of(self.watches, key, self.now)
        out: list[UnmetRule] = []
        if ReasonCode.UNREGISTERED_NOT_PERSISTENT in codes:
            code, need = ReasonCode.UNREGISTERED_NOT_PERSISTENT, self.input.min_age.total_seconds()
            age = max(0.0, (self.now - as_utc(w.since)).total_seconds())
            if age < need:
                out.append(UnmetRule(code, UnmetUnit.SECONDS, age, need, as_utc(w.since) + self.input.min_age))
            if w.scans < self.input.min_scans:
                out.append(UnmetRule(code, UnmetUnit.SCANS, float(w.scans), float(self.input.min_scans)))
        if ReasonCode.UNREGISTERED_TRACKER_HOLD in codes:
            ends = [h.until for h in self.holds if h.kind != "unhealthy" and key in self.held[h.host]]
            until = None if not ends or None in ends else max(as_utc(x) for x in ends if x is not None)
            out.append(UnmetRule(ReasonCode.UNREGISTERED_TRACKER_HOLD, None, None, None, until))
        if ReasonCode.UNREGISTERED_STILL_LISTED in codes:
            until = as_utc(self._checks(key)[-1].checked_at) + LISTING_VALID
            out.append(UnmetRule(ReasonCode.UNREGISTERED_STILL_LISTED, None, None, None, until))
        return tuple(out)

    # -------------------------------------------------------------------------- the tracker's site (5.9, 5.10)
    def _checks(self, key: TorrentKey) -> list[ListingCheck]:
        """Finished checks of this streak, oldest first. What the site showed before the tracker's message says nothing
        about it, and a check from the future (clock) is no evidence. Without a trailing run of "no answer" if a real
        answer is still valid."""
        since = as_utc(watch_of(self.watches, key, self.now).since)
        found = sorted(
            (c for c in self.listings.get(key, ()) if since <= as_utc(c.checked_at) <= self.now),
            key=lambda c: as_utc(c.checked_at),
        )
        real = [
            i
            for i, c in enumerate(found)
            if c.result.verdict is not ListingVerdict.NO_ANSWER and self.now - as_utc(c.checked_at) <= LISTING_VALID
        ]
        return found[: real[-1] + 1] if real else found

    def _listing_reason(self, checks: list[ListingCheck]) -> Reason | None:
        """P5, from the last valid answer."""
        if not checks:
            return None
        last = checks[-1]
        verdict, day, site = last.result.verdict, fmt_dt(last.checked_at), last.indexer_name
        if verdict is ListingVerdict.NO_ANSWER:
            why = _NO_ANSWER_TEXT.get(last.result.cause, "it gave no usable answer") if last.result.cause else "unknown"
            return Reason(ReasonCode.LISTING_NO_ANSWER, f"{site or 'The site'} could not be asked on {day}: {why}")
        if self.now - as_utc(last.checked_at) > LISTING_VALID:
            return None
        if verdict is ListingVerdict.LISTED:
            text = f"{site} still listed this torrent on {day}, although its tracker says it is gone"
            return Reason(ReasonCode.UNREGISTERED_STILL_LISTED, text)
        if verdict is ListingVerdict.MAYBE_LISTED:
            text = f"{site} showed an entry on {day} that may be this torrent; it gives no hash to be sure"
            return Reason(ReasonCode.LISTING_MAYBE, text)
        text = f"{site} showed other releases of this title on {day}, but not this one; this supports the tracker"
        return Reason(ReasonCode.LISTING_ABSENT, text)

    def _auto(
        self, a: TorrentAssessment, choice: DataChoice, checks: list[ListingCheck], stops: list[Reason]
    ) -> AutoRemoval:
        """5.10 A1. Describes only: nothing is removed without the owner's approval."""
        why = list(stops)
        o = self.observations.get(a.key)
        hosts = {s.host for s, _ in o.statuses if s.host} if o is not None else set()
        others = min((self.health[h].working for h in hosts if h in self.health), default=0)
        if others < MIN_OTHERS:
            text = f"Only {others} other torrent(s) of its tracker work now; {MIN_OTHERS} are needed to be sure"
            why.append(Reason(ReasonCode.AUTO_FEW_OTHERS, text))
        if choice not in (DataChoice.KEEP, DataChoice.KEEP_REQUIRED):
            text = "Its files would be deleted, or stay behind without a torrent; you decide that"
            why.append(Reason(ReasonCode.AUTO_DATA_NOT_KEPT, text))
        confirmed = self._confirmed(checks)
        if len(confirmed) < 2:
            have = "not yet" if not confirmed else "once"  # when: ``confirmed_at``
            text = f"The tracker's site must miss it twice, at least a day apart, and lately; so far {have}"
            why.append(Reason(ReasonCode.AUTO_NOT_CONFIRMED, text))
        return AutoRemoval(not why, tuple(why), confirmed)

    def _confirmed(self, checks: list[ListingCheck]) -> tuple[datetime, ...]:
        """The first and the latest "absent" that count: no answer since the first says that it is, or may be, there."""
        absent: list[datetime] = []
        for c in checks:
            if c.result.verdict is ListingVerdict.ABSENT:
                absent.append(as_utc(c.checked_at))
            elif c.result.verdict is not ListingVerdict.NO_ANSWER:
                absent.clear()
        if not absent or self.now - absent[-1] > LISTING_VALID:
            return ()
        return (absent[0], absent[-1]) if absent[-1] - absent[0] >= CONFIRM_APART else (absent[0],)

    def _skip(self, t: TorrentInfo, same, other, linked, unread) -> list[Reason]:
        """Cross-seed policy ``skip`` (6.4): a torrent that shares data, or may, is left alone."""
        if self.policy.cross_seed_policy is not CrossSeedPolicy.SKIP:
            return []
        out: list[Reason] = []
        if same or other:
            n = len(same) + len(other)
            out.append(
                Reason(
                    ReasonCode.CROSS_SEED_SKIPPED, f"Shares data with {n} other torrent(s); cross-seed policy is skip"
                )
            )
        if linked and self.policy.cross_seeds_use_hardlinks is not True:
            msg = f"{len(linked)} other torrent(s) in this client have the same files in another directory"
            out.append(Reason(ReasonCode.POSSIBLE_LINKED_COPY, f"{msg}; cross-seed policy is skip"))
        if t.file_list_problem:
            msg = f"the client gave no usable file list: {t.file_list_problem}"
            out.append(Reason(ReasonCode.FILE_LIST_UNUSABLE, f"{msg}; cross-seed policy is skip"))
        if unread:
            msg = self.shared.unread.text(unread)
            out.append(Reason(ReasonCode.UNREAD_CLIENT_DATA_KEPT, f"{msg}; cross-seed policy is skip"))
        return out

    def _waits(self, a: TorrentAssessment) -> tuple[list[Reason], datetime | None]:
        """U4, U5, U6, 6.6 and failed sources, with the best estimate of when they are over."""
        ua = a.unregistered
        assert ua is not None
        wait: list[Reason] = []
        o = self.observations.get(a.key)
        w = watch_of(self.watches, a.key, self.now)
        ready = as_utc(w.since) + self.input.min_age
        at: datetime | None = ready
        if o is None or o.overall is not TrackerClass.UNREGISTERED:
            wait.append(
                Reason(
                    ReasonCode.UNREGISTERED_NOT_CONFIRMED,
                    "The tracker's answer could not be read in this scan; it must still say so",
                )
            )
            at = None
        elif not o.all_trackers:
            wait.append(
                Reason(
                    ReasonCode.UNREGISTERED_OTHER_TRACKERS,
                    "The client does not show what every tracker of this torrent says, so one may still have it",
                )
            )
            at = None
        for hold in self.holds:
            if a.key in self.held[hold.host]:
                days = self.input.hold_days if hold.kind != "unhealthy" else None
                end = as_utc(w.since) + timedelta(days=days) if days is not None else None
                wait.append(self._hold_reason(hold, end))
                at = None if end is None else _not_before(at, end)
        if w.paused and not any(r.code in _HOLDS for r in wait):  # the streak has not started again yet
            wait.append(
                Reason(
                    ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY,
                    "Its tracker had problems in the last scan; the waiting time starts again when it works",
                )
            )
            at = None
        if self.now < ready or w.scans < self.input.min_scans:
            age = max(0.0, (self.now - as_utc(w.since)).total_seconds())
            wait.append(
                Reason(
                    ReasonCode.UNREGISTERED_NOT_PERSISTENT,
                    f"Unregistered for {fmt_hours(age)} in {w.scans} scan(s); needs "
                    f"{fmt_hours(self.input.min_age.total_seconds())} and {self.input.min_scans} scans",
                )
            )
            if self.now >= ready:  # only scans are missing: when they run is not known here
                at = None
        back = self.reappeared.get(a.key)
        if back is not None and self.now <= back:
            wait.append(_BACK_NOW)
        if self.failed:
            wait.append(
                Reason(ReasonCode.INSTANCE_UNAVAILABLE, f"Could not read {', '.join(self.failed)}; nothing is certain")
            )
            at = None
        return wait, at

    def _hold_reason(self, hold: TrackerHold, until: datetime | None) -> Reason:
        health, host = self.health[hold.host], hold.host
        cannot_tell = "we cannot tell a deleted torrent from a tracker problem"
        if hold.kind == "unhealthy":
            code = ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY
            if health.healthy is None:
                return Reason(
                    code, f"Most torrents of {host} have no answer yet (client just started?), so {cannot_tell}"
                )
            text = f"{host} has problems: {health.problems} of {health.torrents} torrents report errors"
            return Reason(code, f"{text} and {health.working} work, so {cannot_tell}")
        when = "until the tracker's other torrents work again" if until is None else f"until {fmt_dt(until)}"
        end = f"held {when}, or until you release the tracker"
        if health.working:
            text = f"{hold.unregistered} of {hold.total} torrents of {host} are unregistered, which looks like a"
            return Reason(ReasonCode.UNREGISTERED_TRACKER_HOLD, f"{text} tracker problem; {end}")
        text = f"No other torrent shows that {host} works, so {cannot_tell}; {end}"
        return Reason(ReasonCode.UNREGISTERED_TRACKER_HOLD, text)

    def _data_choice(self, a: TorrentAssessment, t: TorrentInfo, same, other, linked, unread) -> tuple[DataChoice, str]:
        """U7: what may happen to the data, and why it stays."""
        required = self._in_use(a, t, same, other, linked, unread)
        if required is not None:
            return DataChoice.KEEP_REQUIRED, required
        # Only a torrent's own grab counts; a cross-seed carries the instances and items of its parents.
        if not a.instance_ids or a.cross_seed_parents:
            return DataChoice.KEEP, "no Sonarr/Radarr instance grabbed this torrent"
        if not set(a.instance_ids) <= {m.media.instance_id for m in a.media}:
            return DataChoice.KEEP, "it was grabbed but never imported"
        rest = [m for m in a.media if m.status is not MediaStatus.REPLACED]
        if rest:
            n, what = len(rest), noun([m.media.media_type for m in rest], len(rest))
            return DataChoice.KEEP, f"{n} {what} from it have no file in the library, so this may be the last copy"
        if not t.is_complete:
            return DataChoice.KEEP, "the download is not complete"
        if a.unaccounted_files:
            return DataChoice.KEEP, f"{a.unaccounted_files} video file(s) in it match no recorded import"
        return DataChoice.DELETE, ""

    def _in_use(self, a: TorrentAssessment, t: TorrentInfo, same, other, linked, unread) -> str | None:
        if self.failed:
            return f"could not read {', '.join(self.failed)}, which may use it"
        used = [m for m in a.media if m.status in (MediaStatus.CURRENT, MediaStatus.UNKNOWN)]
        if used:
            return f"{len(used)} {noun([m.media.media_type for m in used], len(used))} use it, or may use it"
        if a.key[1] in self.queued:
            return "it is still in the Sonarr/Radarr queue"
        listed = next((c for c in a.media_server_checks if c.listed), None)
        if listed is not None:
            return f"{listed.server_name} lists a file from it"
        sharers = len(same) + len(other) + len(linked)
        if sharers:
            return f"{sharers} other torrent(s) use the same data, or may use it"
        if unread:
            return self.shared.unread.text(unread)
        if t.file_list_problem:
            return f"the client gave no usable file list: {t.file_list_problem}"
        if not t.files:
            return "the file list of this torrent is not known"
        if not normalize_path(t.content_path):
            return "the client does not say where the data is"
        return self.use.of(t, self.shared.paths[a.key], self.shared.sigs[a.key])


def merge(superseded: CandidateDecision | None, unregistered: CandidateDecision) -> CandidateDecision:
    """U9: one candidate per torrent. The superseded path wins when it is eligible by its own rules and removes the
    torrent, else an eligible unregistered decision; if neither is, the candidate stays superseded and says why the
    other path waits."""
    if superseded is None:
        return unregistered
    if superseded.status is DecisionStatus.KEEP:  # an exclusion or cross-seed ``skip``
        return superseded
    eligible = superseded.status is DecisionStatus.ELIGIBLE
    if eligible and superseded.action in _REMOVALS:
        return superseded
    if unregistered.status is DecisionStatus.ELIGIBLE:
        return unregistered
    if eligible:  # pause or tag, while the unregistered path still waits
        return superseded
    extra = tuple(r for r in unregistered.reasons if r.code in _APPENDED)
    return dataclasses.replace(superseded, reasons=superseded.reasons + extra)


__all__ = ["UnregisteredRules", "merge"]

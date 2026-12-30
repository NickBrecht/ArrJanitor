"""A torrent on its tracker's own site (SPEC 5.9 P3, P4): what to search for and what an answer means.

"Not found" is never proof. A search only knows titles, so the answer has to show that it could have found the torrent:
complete, other releases of the same title in it, and a living torrent found the same way a moment before. Any doubt is
"no answer", or "maybe" when an entry could be ours.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from arrjanitor.contracts.models import TorrentInfo, normalize_hash
from arrjanitor.contracts.prowlarr import (
    ListingCause,
    ListingResult,
    ListingVerdict,
    SearchAnswer,
    SearchResult,
    SearchStatus,
    SearchTarget,
    looks_cut_off,
)

SIZE_TOLERANCE = 0.005  # sites round "1.37 GiB"

_EXTENSION = re.compile(r"\.(?:mkv|mp4|m4v|avi|m2ts|ts|wmv|mov|iso|zip|rar|torrent)$", re.IGNORECASE)
_GROUP_IN_FRONT = re.compile(r"^\s*(?:\[[^\]]*\]\s*)+")
_ABSOLUTE = re.compile(r"\s-\s\d{2,4}(?:v\d)?(?![\w-])")  # "Show - 05": the title ends in front of it
_EPISODE = re.compile(r"\b(?:s(\d{1,4})\s?e(\d{1,4})(?:e\d{1,4})*|(\d{1,2})x(\d{2,3}))\b")
_SEASONS = re.compile(r"\bs\d{1,2}\s(?:to\s)?s\d{1,2}\b|\bseasons\s\d")  # several: no single season to ask for
_SEASON = re.compile(r"\b(?:s|season\s?)(\d{1,4})\b")
_DATE = re.compile(r"\b((?:19|20)\d\d)\s(?:0[1-9]|1[0-2])\s(?:0[1-9]|[12]\d|3[01])\b")
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_RESOLUTION = re.compile(r"\b\d{3,4}[pi]\b")
_TECHNICAL = re.compile(
    r"\b(?:\d{3,4}[pi]|4k|uhd|remux|blu\s?ray|bd\s?rip|br\s?rip|web\s?dl|web\s?rip|web|hdtv|pdtv|dvd\s?rip|dvdr?|xvid|"
    r"[xh]\s?26[45]|hevc|av1|proper|repack|complete|multi|dual\saudio)\b"
)


def _words(text: str) -> str:
    """Lower-case words and numbers with single spaces: no accents, apostrophes or punctuation."""
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['’‘`´]", "", text)
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def _name(text: str) -> str:
    return _words(_EXTENSION.sub("", text.strip()))


@dataclass(frozen=True, slots=True)
class _Release:
    title: str  # "" when the name holds none
    mark: str  # "S01", a year, or ""
    alone: str  # the title for comparisons
    narrower: str | None  # the episode, else the resolution


@lru_cache(maxsize=4096)  # the answers of one run name the same releases again and again
def _read(release: str) -> _Release:
    raw = _EXTENSION.sub("", _GROUP_IN_FRONT.sub("", release.strip()))
    absolute = _ABSOLUTE.search(raw)
    text = _words(raw[: absolute.start()] if absolute else raw)
    cuts = [m.start() for p in (_EPISODE, _SEASONS, _SEASON, _DATE, _TECHNICAL) for m in [p.search(text)] if m]
    end = min(cuts, default=len(text))
    mark, film = "", False
    if _SEASONS.search(text):
        pass
    elif episode := _EPISODE.search(text):
        mark = f"S{int(episode[1] or episode[3]):02d}"
    elif season := _SEASON.search(text):
        mark = f"S{int(season[1]):02d}"
    elif date := _DATE.search(text):
        mark = date[1]
    else:  # a film: the last year in front of the technical part; a title can be a year or contain one
        years = [m for m in _YEAR.finditer(text, 0, end) if m.start() > 0]
        if years:
            end, mark, film = years[-1].start(), years[-1][0], True
    # Releases of one show do not agree on the year after its title, nor on "and" or "&".
    words = [w for w in text[:end].split() if w != "and"]
    if len(words) > 1 and not film and _YEAR.fullmatch(words[-1]):
        words.pop()
    if episode := _EPISODE.search(text):
        narrower: str | None = f"{mark}E{int(episode[2] or episode[4]):02d}" if mark else None
    else:
        resolution = _RESOLUTION.search(text)
        narrower = f"{mark} {resolution[0]}".strip() if resolution else None
    return _Release(text[:end].strip(), mark, " ".join(words), narrower)


def search_target(torrent: TorrentInfo, release_title: str | None = None) -> SearchTarget | None:
    """How to look for this torrent (P3): title and season, or title and year; only the title when neither is known.
    Narrower: the episode, else the resolution."""
    for source in (release_title, torrent.name):
        r = _read(source or "")
        if re.search(r"\w{2}", r.title):
            key = (torrent.client_id, normalize_hash(torrent.hash) or "")
            size = torrent.size_bytes if isinstance(torrent.size_bytes, int) and torrent.size_bytes > 0 else 0
            narrow = f"{r.title} {r.narrower}" if r.narrower else None
            return SearchTarget(key, torrent.name, size, f"{r.title} {r.mark}".strip(), r.alone, narrow)
    return None


def _hash(r: SearchResult) -> str | None:
    """A usable info hash of the entry. Anything else (empty, shortened, a text) is no hash: it rules nothing out."""
    h = normalize_hash(r.info_hash)
    return h if h is not None and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", h) else None


def _could_be(target: SearchTarget, r: SearchResult, same_title: bool) -> bool:
    """An entry without a hash that may be this torrent: its name, its size, or nothing to tell them apart by."""
    if _name(r.title) == _name(target.name):
        return True
    known = isinstance(r.size_bytes, int) and r.size_bytes > 0
    if known and target.size_bytes > 0:
        assert r.size_bytes is not None
        return abs(r.size_bytes - target.size_bytes) <= target.size_bytes * SIZE_TOLERANCE
    return same_title


def _complete(answer: SearchAnswer) -> bool:
    """Nothing shows that the list was cut off. A full page counts as cut, whatever the caller says."""
    return answer.complete is True and not looks_cut_off(len(answer.results), None)


_UNUSABLE = {
    SearchStatus.LIMIT: ListingCause.LIMIT,
    SearchStatus.INDEXER_DOWN: ListingCause.INDEXER_DOWN,
}


def judge_search(target: SearchTarget, answer: SearchAnswer, control: bool | None) -> ListingResult:
    """P4, first match."""
    if answer.status is not SearchStatus.OK:
        cause = _UNUSABLE.get(answer.status, ListingCause.FAILED)
        return ListingResult(ListingVerdict.NO_ANSWER, cause, len(answer.results), 0, False)
    entries = [(r, _hash(r), _read(r.title).alone == target.title) for r in answer.results]
    same = sum(s for _, _, s in entries)
    ours = target.key[1]

    def result(verdict: ListingVerdict, cause: ListingCause | None = None, by_hash: bool = False) -> ListingResult:
        return ListingResult(verdict, cause, len(entries), same, by_hash)

    # clients name a v2 torrent by the first 40 digits of its hash
    if len(ours) >= 40 and any(h is not None and h[: len(ours)] == ours for _, h, _ in entries):
        return result(ListingVerdict.LISTED, by_hash=True)
    if any(h is None and _could_be(target, r, s) for r, h, s in entries):
        return result(ListingVerdict.MAYBE_LISTED)
    by_hash = same > 0 and all(h is not None for _, h, s in entries if s)
    if not _complete(answer):
        return result(ListingVerdict.NO_ANSWER, ListingCause.CUT_OFF, by_hash)
    if not same:
        return result(ListingVerdict.NO_ANSWER, ListingCause.EMPTY)
    if control is not True:
        cause = ListingCause.NO_CONTROL if control is None else ListingCause.CONTROL_FAILED
        return result(ListingVerdict.NO_ANSWER, cause, by_hash)
    return result(ListingVerdict.ABSENT, by_hash=by_hash)


__all__ = ["judge_search", "search_target"]

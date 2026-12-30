"""Prowlarr as a second opinion on unregistered torrents (SPEC 5.9). Implemented by Integrations in
``arrjanitor.integrations.prowlarr`` with factory
``arrjanitor.integrations.factory.make_prowlarr_client(config: ProwlarrConfig) -> ProwlarrClient``.

Synchronous and read-only. ``test_connection`` and ``indexers`` raise only ``contracts.errors`` exceptions. A search
never raises for a problem of one indexer: it says so in ``SearchAnswer.status``. Never downloads a .torrent (a tracker
may count that as a grab), never follows redirects, never logs or returns the API key, download links or info links.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from .models import ConnectionTestResult

SEARCH_LIMIT = 100  # results asked for. Not every indexer keeps to it: 194 were seen for 100
PAGE_SIZES = (25, 50, 75, 100)  # an answer with exactly so many, looks like a full page
MIN_HIGHEST = 10  # below this "as many as ever before" says nothing about a page size


@dataclass(frozen=True, slots=True)
class ProwlarrConfig:
    url: str
    api_key: str = field(repr=False)  # X-Api-Key header only
    timeout_s: float = 30.0
    verify_tls: bool = True


@dataclass(frozen=True, slots=True)
class IndexerInfo:
    id: int
    name: str
    enabled: bool
    torrents: bool  # False = Usenet
    hosts: tuple[str, ...]  # lowercase host names of its site addresses, for the suggestion in 5.9 P2
    healthy: bool  # False while Prowlarr has it switched off after errors
    problem: str | None = None  # why not healthy, no secrets


class SearchStatus(StrEnum):
    OK = "ok"  # the indexer really answered; ``results`` may still be empty
    LIMIT = "limit"  # Prowlarr or the indexer refused because of a query limit
    INDEXER_DOWN = "indexer_down"  # switched off, unhealthy, or its request failed (also behind a 200 with [])
    FAILED = "failed"  # Prowlarr itself did not answer usably


@dataclass(frozen=True, slots=True)
class SearchResult:
    title: str
    size_bytes: int | None  # None = not reported
    info_hash: str | None  # normalize_hash; None when this indexer does not give one
    seeders: int | None = None


@dataclass(frozen=True, slots=True)
class SearchAnswer:
    status: SearchStatus
    results: tuple[SearchResult, ...] = ()  # as given, every page asked for; () unless OK
    # the adapter: True if Prowlarr gave no sign of a cut. The runner sets it to False when ``looks_cut_off``
    complete: bool = False
    error: str | None = None  # short text without secrets


def looks_cut_off(count: int, highest: int | None, limit: int = SEARCH_LIMIT) -> bool:
    """SPEC 5.9 P4: entries may be missing from an answer of ``count`` results. ``highest``: the most results this
    indexer gave for any OTHER query, None if there was none. The same query gives the same number again."""
    if count >= limit or count in PAGE_SIZES:
        return True
    return highest is not None and count >= MIN_HIGHEST and count == highest


@runtime_checkable
class ProwlarrClient(Protocol):
    config: ProwlarrConfig

    def test_connection(self) -> ConnectionTestResult:
        """Must exercise the API key. Never raises. The message names the version and the number of torrent indexers."""
        ...

    def indexers(self) -> list[IndexerInfo]:
        """Every indexer, sorted by id."""
        ...

    def search(
        self, indexer_id: int, query: str, *, limit: int = SEARCH_LIMIT, timeout_s: float | None = None
    ) -> SearchAnswer:
        """One text search on one indexer. OK only when it is certain that the indexer was asked and answered: Prowlarr
        can hide the error of an indexer behind an empty answer, so the adapter also looks at Prowlarr's own record of
        that query (successful, number of results). If that record is missing or disagrees: INDEXER_DOWN.
        ``timeout_s``: for each request of this search, never more than the configured one."""
        ...

    def close(self) -> None: ...


# ------------------------------------------------------------------------------------ what is known about a torrent


class ListingVerdict(StrEnum):
    """What the tracker's own site shows about one torrent (SPEC 5.9 P4)."""

    LISTED = "listed"  # found by its info hash: contradicts "unregistered"
    MAYBE_LISTED = "maybe_listed"  # no hashes there, but an entry with its size or its name
    ABSENT = "absent"  # a usable search shows other releases of the title, not this one. Supports, never proves
    NO_ANSWER = "no_answer"  # see ListingCause; changes nothing


class ListingCause(StrEnum):
    """Why there is no answer."""

    INDEXER_DOWN = "indexer_down"
    FAILED = "failed"
    LIMIT = "limit"  # Prowlarr's or ArrJanitor's own daily limit
    CUT_OFF = "cut_off"  # as many results as were asked for
    EMPTY = "empty"  # no result at all, or none for this title
    CONTROL_FAILED = "control_failed"  # a living torrent of the same tracker was not found the same way
    NO_CONTROL = "no_control"  # no living torrent there to compare with
    NO_TITLE = "no_title"  # no usable title in the release name
    NO_INDEXER = "no_indexer"  # its tracker is not paired with an indexer


@dataclass(frozen=True, slots=True)
class SearchTarget:
    """One torrent as it is looked for. Built by ``engine.search_target``."""

    key: tuple[int, str]  # (client_id, info hash)
    name: str
    size_bytes: int  # 0 = unknown
    query: str  # title and season, or title and year
    title: str  # comparison form of the title alone; decides what counts as "another release of it"
    narrow_query: str | None = None  # asked once when the answer to ``query`` looks cut off; None = cannot be narrowed


@dataclass(frozen=True, slots=True)
class ListingResult:
    """Output of ``engine.judge_search`` for one torrent."""

    verdict: ListingVerdict
    cause: ListingCause | None  # set iff NO_ANSWER
    results: int  # entries in the answer
    same_title: int  # of them for the same title
    by_hash: bool  # the answer carried info hashes for the entries that matter


@dataclass(frozen=True, slots=True)
class ListingCheck:
    """One finished check, as the runner stores it."""

    checked_at: datetime
    result: ListingResult
    indexer_name: str


__all__ = [
    "SEARCH_LIMIT",
    "IndexerInfo",
    "ListingCause",
    "ListingCheck",
    "ListingResult",
    "ListingVerdict",
    "ProwlarrClient",
    "ProwlarrConfig",
    "SearchAnswer",
    "SearchResult",
    "SearchStatus",
    "SearchTarget",
    "looks_cut_off",
]

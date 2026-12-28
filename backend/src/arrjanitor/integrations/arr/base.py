"""Common Sonarr/Radarr v3 client: auth, status, paged history (full + incremental), queue."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from arrjanitor.contracts.errors import IntegrationError, ProtocolError
from arrjanitor.contracts.models import (
    ArrHistoryEvent,
    ArrInstanceConfig,
    ArrKind,
    ArrSnapshot,
    ConnectionTestResult,
    LibraryItem,
    MediaRef,
    MediaType,
    normalize_hash,
)

from ..common import parse_dt, to_int
from ..diagnose import explain
from ..http import BaseUrl, HttpSession, RetryPolicy, parse_base_url
from .history_cache import (
    DEFAULT_HISTORY_CACHE,
    HistoryCache,
    HistoryState,
    LibraryState,
    decode_state,
    encode_state,
)
from .parse import parse_history_record

if TYPE_CHECKING:
    from arrjanitor.contracts.history_store import HistoryStateStore

log = logging.getLogger("arrjanitor.integrations.arr")

API = "/api/v3"
HISTORY_PAGE_SIZE = 1000
QUEUE_PAGE_SIZE = 500
MAX_PAGES = 100_000  # hard stop against a server that never ends (100M records)
MAX_TIE_REPAIRS = 200  # same-date groups re-read per full read before giving up (each is one request)


class ArrClientBase:
    """Implements arrjanitor.contracts.arr.ArrClient; subclasses set KIND/APP_NAME/MEDIA_TYPE and fetch_library."""

    KIND: ArrKind
    APP_NAME: str
    MEDIA_TYPE: MediaType
    MIN_MAJOR: int
    QUEUE_UNKNOWN_PARAM: str

    def __init__(
        self,
        config: ArrInstanceConfig,
        *,
        history_cache: HistoryCache | None = None,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        history_page_size: int = HISTORY_PAGE_SIZE,
        history_store: HistoryStateStore | None = None,
    ) -> None:
        self.config = config
        self._store = history_store
        # set by fetch_history for fetch_library: the state just read, and the series ids of records that are new
        # since the previous consistent read (None = unknown: a full history read, or no history read yet)
        self._state: HistoryState | None = None
        self._changed_series: set[int] | None = None
        self._new_series: set[int] = set()
        self.service = f"{self.APP_NAME} '{config.name}'"
        self._cache = DEFAULT_HISTORY_CACHE if history_cache is None else history_cache
        self._clock = clock or (lambda: datetime.now(UTC))
        self._page_size = max(1, history_page_size)
        self._config_error: IntegrationError | None = None
        self._http: HttpSession | None = None
        try:
            base = parse_base_url(config.url, strip_suffixes=("/api/v3", "/api"))
        except ProtocolError as exc:
            self._config_error = ProtocolError(f"{self.service}: {exc}", service=self.service)
            base = BaseUrl("http://invalid.invalid", None, None)
        if not config.api_key:
            self._config_error = self._config_error or ProtocolError(
                f"{self.service}: API key is not set", service=self.service
            )
        kwargs: dict[str, Any] = {}
        if sleep is not None:
            kwargs["sleep"] = sleep
        self._http = HttpSession(
            service=self.service,
            base=base,
            timeout_s=config.timeout_s,
            verify_tls=config.verify_tls,
            headers={"X-Api-Key": config.api_key or ""},
            auth=(base.username, base.password or "") if base.username else None,
            retry=retry,
            transport=transport,
            **kwargs,
        )
        self._cache_key = HistoryCache.key(config.id, self.KIND.value, base.base, config.api_key or "")

    # ------------------------------------------------------------------------------------------ protocol
    @property
    def kind(self) -> ArrKind:
        return self.KIND

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def __enter__(self) -> ArrClientBase:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def test_connection(self) -> ConnectionTestResult:
        try:
            status = self.system_status()
        except IntegrationError as exc:
            msg = explain(self.APP_NAME, exc, base_url=self._http.base.base if self._http else "",
                          timeout_s=self.config.timeout_s)  # fmt: skip
            return ConnectionTestResult(ok=False, message=msg)
        app = str(status.get("appName") or "").strip()
        version = str(status.get("version") or "").strip() or None
        if app and app.lower() != self.APP_NAME.lower():
            other = {"sonarr": 8989, "radarr": 7878}.get(app.lower())
            port = f" (usually port {8989 if self.APP_NAME == 'Sonarr' else 7878})" if other else ""
            return ConnectionTestResult(
                ok=False,
                message=f"{self.service}: this URL is {app}, not {self.APP_NAME}: choose the {app} type for it, "
                f"or use {self.APP_NAME}'s address{port}",
                version=version,
            )
        if not app:
            return ConnectionTestResult(
                ok=False, message=f"{self.service}: this URL did not answer like {self.APP_NAME} (no appName)"
            )
        major = to_int((version or "").split(".")[0]) if version else None
        if major is not None and major < self.MIN_MAJOR:
            return ConnectionTestResult(
                ok=False,
                message=f"{self.service}: {self.APP_NAME} {version} is too old: ArrJanitor needs {self.APP_NAME} "
                f"{self.MIN_MAJOR} or newer (its history records differ); update {self.APP_NAME}",
                version=version,
            )
        return ConnectionTestResult(ok=True, message=f"Connected to {self.APP_NAME} {version or '(unknown version)'}",
                                    version=version)  # fmt: skip

    def system_status(self) -> dict[str, Any]:
        data = self._get_json(f"{API}/system/status")
        if not isinstance(data, dict):
            raise ProtocolError(f"{self.service}: unexpected system/status response", service=self.service)
        return data

    def fetch_history(self) -> list[ArrHistoryEvent]:
        """Full history. Incremental when a previous full read exists, either in the process cache or in the
        ``history_store`` (state persisted across restarts, SPEC 4.5); see history_cache."""
        self._check_config()
        state = self._cache.get(self._cache_key)
        if state is None and self._store is not None:
            state = decode_state(self._load_blob(), self._cache_key, self.config.id)
            if state is not None:
                log.info("%s: resuming history from saved state (%d records)", self.service, len(state.known_ids))
        now = self._clock()
        if state is not None and now - state.full_synced_at < self._cache.full_sync_every:
            try:
                updated = self._incremental(state, now)
            except IntegrationError:
                self._cache.drop(self._cache_key)
                raise
            if updated is not None:
                self._state, self._changed_series = updated, self._new_series
                self._cache.put(self._cache_key, updated)
                self._save_blob(updated)  # after every consistent read (SPEC 4.5)
                return list(updated.events.values())
            log.info("%s: incremental history check failed, doing a full read", self.service)
        state = self._full_history(now)
        self._state, self._changed_series = state, None
        self._cache.put(self._cache_key, state)
        self._save_blob(state)
        return list(state.events.values())

    def _remember_library(self, library: LibraryState) -> None:
        """Attach a consistent library read to the current state and persist it (Sonarr)."""
        if self._state is None:
            return
        self._state.library = library
        self._save_blob(self._state)

    def _load_blob(self) -> bytes | None:
        assert self._store is not None
        try:
            blob = self._store.load(self.config.id)
        except Exception:  # noqa: BLE001 - the contract says load never raises; be safe anyway
            log.warning("%s: could not load saved history state", self.service)
            return None
        return blob if isinstance(blob, bytes | bytearray) else None

    def _save_blob(self, state: HistoryState) -> None:
        if self._store is None:
            return
        try:
            self._store.save(self.config.id, encode_state(self._cache_key, state))
        except Exception:  # noqa: BLE001 - a store failure must not fail a good history read
            log.warning("%s: could not save history state; the next start reads the full history", self.service)

    def fetch_history_since(self, since: datetime) -> list[ArrHistoryEvent]:
        """Records with date >= since, newest pages first, without touching the cache."""
        self._check_config()
        out: dict[int, ArrHistoryEvent] = {}
        for records, _total in self._history_pages("descending"):
            oldest: datetime | None = None
            for rec in records:
                d = parse_dt(rec.get("date")) if isinstance(rec, dict) else None
                if d is not None and (oldest is None or d < oldest):
                    oldest = d
                if d is None or d < since:
                    continue
                ev = parse_history_record(rec, instance_id=self.config.id, media_type=self.MEDIA_TYPE)
                if ev is not None:
                    out[ev.event_id] = ev
            if oldest is not None and oldest < since:
                break
        return list(out.values())

    def fetch_library(self) -> Mapping[MediaRef, LibraryItem]:  # pragma: no cover - abstract
        raise NotImplementedError

    def fetch_queue_download_ids(self) -> frozenset[str]:
        """Download ids of every queue record, proven complete against ``totalRecords``.

        An id left out would stop protecting a download the arr still works on, so a short read is never returned.
        The queue is live: when it changes between pages (another total, a record seen twice, fewer records than
        announced) it is read once more from the start, then ProtocolError. Residual blind spot: one record gone
        and one added between the same two page requests can look unchanged."""
        self._check_config()
        problem = ""
        for _ in range(2):
            ids, problem = self._read_queue()
            if not problem:
                return frozenset(ids)
            log.debug("%s: queue read incomplete (%s)", self.service, problem)
        raise ProtocolError(f"{self.service}: could not read the whole queue ({problem})", service=self.service)

    def _read_queue(self) -> tuple[set[str], str]:
        """One pass over the queue: (download ids, "" or why the pass is not provably complete)."""
        ids: set[str] = set()
        seen: set[int] = set()
        count = 0
        first_total: int | None = None
        for page in range(1, MAX_PAGES + 1):
            data = self._get_json(
                f"{API}/queue",
                params={"page": page, "pageSize": QUEUE_PAGE_SIZE, self.QUEUE_UNKNOWN_PARAM: "true"},
            )
            records, total = self._paged(data, "queue")
            if first_total is None:
                first_total = total
            elif total != first_total:
                return ids, "it changed while it was read"
            page_ids: set[int] = set()
            for rec in records:
                download_id = rec.get("downloadId") if isinstance(rec, dict) else 0
                if not (download_id is None or isinstance(download_id, str)):
                    raise ProtocolError(f"{self.service}: unusable record in the queue", service=self.service)
                h = normalize_hash(download_id)
                if h:
                    ids.add(h)
                rid = to_int(rec.get("id"))
                if rid is not None:
                    page_ids.add(rid)
            if page_ids & seen:
                return ids, "it changed while it was read"
            seen |= page_ids
            count += len(records)
            if count >= total:
                return ids, ""
            if not records:
                return ids, f"{count} of {total} records"
        return ids, "too many pages"

    def snapshot(self) -> ArrSnapshot:
        fetched_at = self._clock()
        events = tuple(self.fetch_history())
        library = self.fetch_library()
        queue = self.fetch_queue_download_ids()
        return ArrSnapshot(
            instance_id=self.config.id,
            kind=self.KIND,
            name=self.config.name,
            fetched_at=fetched_at,
            events=events,
            library=library,
            queue_download_ids=queue,
        )

    # --------------------------------------------------------------------------------------------- history
    def _history_pages(self, direction: str, *, page_size: int | None = None) -> Iterator[tuple[list[Any], int]]:
        size = page_size or self._page_size
        page = 1
        while page <= MAX_PAGES:
            data = self._get_json(
                f"{API}/history",
                params={"page": page, "pageSize": size, "sortKey": "date", "sortDirection": direction},
            )
            records, total = self._paged(data, "history")
            yield records, total
            if not records or page * size >= total:
                return
            page += 1
        raise ProtocolError(f"{self.service}: history paging did not terminate", service=self.service)

    def _full_history(self, now: datetime) -> HistoryState:
        """Read every record (ascending by date) and prove completeness against ``totalRecords``.

        Same-date records have no defined order on the server, so separate page queries may order a tie group
        differently: a group that straddles a page boundary can then show one record twice and hide another.
        Records are de-duplicated by id; when ids are missing, every tie group that crosses a page boundary is
        re-read in ONE request whose page window covers the whole group (``_repair_ties``). Appends during
        the read land on later pages (ascending) and are picked up because paging follows the newest
        ``totalRecords``. Deletions while paging (``totalRecords`` went down) or records inserted with old dates
        (count short): one full re-read, then ProtocolError. A partial history is never returned. Residual
        blind spot: one deletion and one append between the same two page requests keep the total constant.
        """
        for attempt in (1, 2):
            acc = _HistoryAccumulator(self.config.id, self.MEDIA_TYPE)
            pages: list[_PageInfo] = []
            last_total = 0
            shrank = False
            for records, total in self._history_pages("ascending"):
                # a smaller totalRecords means records were deleted while paging: offsets moved back and a
                # record may have been skipped even if the unique count still matches (deleted one seen earlier)
                shrank = shrank or (bool(pages) and total < last_total)
                last_total = total
                pages.append(acc.add_page(records))
            if not shrank and len(acc.known) < last_total and pages:
                self._repair_ties(acc, pages, last_total)
            if not shrank and len(acc.known) == last_total:
                log.info("%s: read %d history records (%d relevant)", self.service, len(acc.known), len(acc.events))
                return HistoryState(
                    events=acc.events, known_ids=acc.known, newest=acc.newest, full_synced_at=now, synced_at=now
                )
            log.warning(
                "%s: history changed while paging (%d unique of %d), retry %d",
                self.service,
                len(acc.known),
                last_total,
                attempt,
            )
        raise ProtocolError(f"{self.service}: history changed while it was being read; try again", service=self.service)

    def _repair_ties(self, acc: _HistoryAccumulator, pages: list[_PageInfo], total: int) -> None:
        """Re-read each same-date group that crosses a page boundary with a window that contains all of it."""
        size = self._page_size
        groups = tie_groups(pages, size)
        if not groups:
            return
        log.info(
            "%s: %d history ids missing; re-reading %d same-date group(s)",
            self.service,
            total - len(acc.known),
            len(groups),
        )
        for start, end in groups[:MAX_TIE_REPAIRS]:
            window = covering_page(start, end, cap=max(4 * size, 4 * (end - start), 2000))
            if window is None:
                log.warning("%s: same-date group of %d records is too large to re-read", self.service, end - start)
                continue
            page, page_size = window
            data = self._get_json(
                f"{API}/history",
                params={"page": page, "pageSize": page_size, "sortKey": "date", "sortDirection": "ascending"},
            )
            records, _total = self._paged(data, "history")
            acc.add_page(records)
            if len(acc.known) >= total:
                return

    def _incremental(self, state: HistoryState, now: datetime) -> HistoryState | None:
        """Read newest pages until older than (newest - overlap). Returns None if a full read is needed."""
        if state.newest is None:
            return None
        stop_before = state.newest - self._cache.overlap
        new_events: dict[int, ArrHistoryEvent] = {}
        new_ids: set[int] = set()
        self._new_series: set[int] = set()
        newest = state.newest
        total_now: int | None = None
        for records, total in self._history_pages("descending", page_size=min(self._page_size, 250)):
            if total_now is None:
                total_now = total
            oldest: datetime | None = None
            for rec in records:
                rid = to_int(rec.get("id")) if isinstance(rec, dict) else None
                d = parse_dt(rec.get("date")) if rid is not None else None
                if rid is None or d is None:
                    continue
                oldest = d if oldest is None or d < oldest else oldest
                newest = d if d > newest else newest
                if rid not in state.known_ids:
                    new_ids.add(rid)
                    sid = to_int(rec.get("seriesId"))
                    if sid:
                        self._new_series.add(sid)
                    ev = parse_history_record(rec, instance_id=self.config.id, media_type=self.MEDIA_TYPE)
                    if ev is not None:
                        new_events[rid] = ev
            if oldest is not None and oldest < stop_before:
                break
        if total_now is None:
            return None
        if len(state.known_ids) + len(new_ids) != total_now:
            # deletions, or records inserted with old dates: cannot reconcile cheaply
            return None
        if not new_ids:
            state.synced_at = now
            return state
        events = dict(state.events)
        events.update(new_events)
        known = set(state.known_ids)
        known.update(new_ids)
        log.info("%s: %d new history records", self.service, len(new_ids))
        return HistoryState(
            events=events,
            known_ids=known,
            newest=newest,
            full_synced_at=state.full_synced_at,
            synced_at=now,
            library=state.library,
        )

    # ------------------------------------------------------------------------------------------- helpers
    def _check_config(self) -> None:
        if self._config_error is not None:
            raise self._config_error

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self._check_config()
        assert self._http is not None
        resp = self._http.request("GET", path, idempotent=True, params=params)
        return self._http.expect_json(resp)

    def _paged(self, data: Any, what: str) -> tuple[list[Any], int]:
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise ProtocolError(f"{self.service}: unexpected {what} response (no records list)", service=self.service)
        total = to_int(data.get("totalRecords"))
        if total is None or total < 0:
            raise ProtocolError(f"{self.service}: unexpected {what} response (no totalRecords)", service=self.service)
        return data["records"], total


# ------------------------------------------------------------------------------------- full-read helpers
@dataclass(slots=True)
class _PageInfo:
    count: int
    first: datetime | None
    last: datetime | None
    lead: int  # records at the start of the page sharing ``first``
    trail: int  # records at the end of the page sharing ``last``


class _HistoryAccumulator:
    def __init__(self, instance_id: int, media_type: MediaType) -> None:
        self.instance_id = instance_id
        self.media_type = media_type
        self.events: dict[int, ArrHistoryEvent] = {}
        self.known: set[int] = set()
        self.newest: datetime | None = None

    def add_page(self, records: list[Any]) -> _PageInfo:
        dates: list[datetime | None] = []
        for rec in records:
            rid = to_int(rec.get("id")) if isinstance(rec, dict) else None
            d = parse_dt(rec.get("date")) if rid is not None else None
            dates.append(d)
            if rid is None:
                continue
            self.known.add(rid)
            if d is not None and (self.newest is None or d > self.newest):
                self.newest = d
            if rid not in self.events:
                ev = parse_history_record(rec, instance_id=self.instance_id, media_type=self.media_type)
                if ev is not None:
                    self.events[rid] = ev
        first = dates[0] if dates else None
        last = dates[-1] if dates else None
        lead = next((i for i, d in enumerate(dates) if d != first), len(dates))
        trail = next((i for i, d in enumerate(reversed(dates)) if d != last), len(dates))
        return _PageInfo(count=len(dates), first=first, last=last, lead=lead, trail=trail)


def tie_groups(pages: list[_PageInfo], page_size: int) -> list[tuple[int, int]]:
    """Position ranges [start, end) of same-date groups that cross a page boundary (merged across pages)."""
    groups: list[tuple[int, int]] = []
    for i in range(len(pages) - 1):
        a, b = pages[i], pages[i + 1]
        if a.last is None or a.last != b.first or not a.count or not b.count:
            continue
        boundary = (i + 1) * page_size
        start, end = boundary - a.trail, boundary + b.lead
        if groups and groups[-1][1] >= start:  # the same date spans several pages
            start = min(start, groups[-1][0])
            groups.pop()
        groups.append((start, end))
    return groups


def covering_page(start: int, end: int, *, cap: int) -> tuple[int, int] | None:
    """(page, pageSize) of the smallest page window (pages are 1-based) containing positions [start, end)."""
    need = end - start
    if need <= 0:
        return None
    for size in range(need, cap + 1):
        if start // size == (end - 1) // size:
            return start // size + 1, size
    return None

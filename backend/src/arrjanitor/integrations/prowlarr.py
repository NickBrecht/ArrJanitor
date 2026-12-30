"""Prowlarr API v1 client (contracts.prowlarr.ProwlarrClient, SPEC 5.9), read-only.

Prowlarr answers a search with 200 and an empty list also when the indexer failed, when the login was refused and when
its own query limit is used up (ReleaseSearchService, HttpIndexerBase). What it does leave is a history record per page
it fetched (``eventType`` "indexerQuery", ``successful``, ``data.queryResults``), and an entry in ``/indexerstatus``
while an indexer is switched off after a failure. ``search`` therefore answers OK only if a new, successful history
record for this query exists and the indexer is not switched off afterwards.

The API key goes only into the ``X-Api-Key`` header. Results contain secrets (``downloadUrl`` and ``magnetUrl`` carry
the API key or a passkey, ``guid`` and ``infoUrl`` may), and so do indexer ``fields`` and the history's ``data.url``:
only the values of the contract's dataclasses leave this module.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from arrjanitor.contracts.errors import IntegrationError, ProtocolError
from arrjanitor.contracts.models import ConnectionTestResult
from arrjanitor.contracts.prowlarr import (
    SEARCH_LIMIT,
    IndexerInfo,
    ProwlarrConfig,
    SearchAnswer,
    SearchResult,
    SearchStatus,
    looks_cut_off,
)

from .common import parse_dt, to_int
from .diagnose import explain
from .http import BaseUrl, HttpSession, RetryPolicy, build_timeout, parse_base_url, tag

log = logging.getLogger("arrjanitor.integrations.prowlarr")

API = "/api/v1"
SERVICE = "Prowlarr"
HISTORY_QUERY = 2  # HistoryEventType.IndexerQuery
HISTORY_PAGE = 30
CONFIRM_WAITS_S = (0.0, 0.3, 0.7, 1.5)  # the record is written after the answer
SPACING_S = 5.0  # between two searches on one indexer
ONCE = RetryPolicy(attempts=1)  # every search counts against the tracker's limits
_FREELEECH = {"freeleech", "freeleechonly"}


def clean_hash(value: Any) -> str | None:
    """40 or 64 hex digits in lower case; 32 characters are base32 (older magnet links)."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", v):
        return v.lower()
    if len(v) == 32:
        try:
            return base64.b32decode(v.upper()).hex()
        except (binascii.Error, ValueError):
            return None
    return None


@dataclass(frozen=True, slots=True)
class _Known:
    """Settings of an indexer that decide what its answers are worth."""

    query_limit: bool  # Prowlarr stops asking it after so many queries a day (or hour), ours and the arrs'
    only_freeleech: bool  # it hides everything else, so nothing can be missing from its answers for sure


class ProwlarrClient:
    def __init__(
        self,
        config: ProwlarrConfig,
        *,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.service = SERVICE
        self._clock = clock
        self._searched: dict[int, float] = {}  # indexer id -> when its last search ended
        self._known: dict[int, _Known] = {}
        self._sleep = sleep
        self._config_error: IntegrationError | None = None
        try:
            base = parse_base_url(config.url, strip_suffixes=("/api/v1", "/api"))
        except ProtocolError as exc:
            self._config_error = ProtocolError(f"{self.service}: {exc}", service=self.service)
            base = BaseUrl("http://invalid.invalid", None, None)
        if not config.api_key and self._config_error is None:
            self._config_error = ProtocolError(f"{self.service}: API key is not set", service=self.service)
        self._http = HttpSession(
            service=self.service,
            base=base,
            timeout_s=config.timeout_s,
            verify_tls=config.verify_tls,
            headers={"X-Api-Key": config.api_key},
            retry=retry,
            transport=transport,
            sleep=sleep,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ProwlarrClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, Any] | None = None, *, retry: RetryPolicy | None = None) -> Any:
        if self._config_error is not None:
            raise self._config_error
        resp = self._http.request("GET", API + path, idempotent=True, retry=retry, params=params)
        return self._http.expect_json(resp)

    def _list(self, path: str, what: str) -> list[dict[str, Any]]:
        data = self._get(path)
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise ProtocolError(f"{self.service}: unexpected {what}", service=self.service)
        return data

    # ------------------------------------------------------------------------------------------- public
    def test_connection(self) -> ConnectionTestResult:
        try:
            status = self._get("/system/status")
            app = status.get("appName") if isinstance(status, dict) else None
            if app != "Prowlarr":
                if isinstance(app, str) and app:
                    raise ProtocolError(f"{self.service}: this URL is {app[:40]}, not Prowlarr", service=self.service)
                raise tag(ProtocolError(f"{self.service}: not Prowlarr", service=self.service), "bad_json")
            version = str(status.get("version") or "") or None
            n = sum(1 for i in self.indexers() if i.torrents and i.enabled)
        except IntegrationError as exc:
            msg = explain("Prowlarr", exc, base_url=self._http.base.base, timeout_s=self.config.timeout_s)
            return ConnectionTestResult(ok=False, message=msg)
        return ConnectionTestResult(
            ok=True, message=f"Connected to Prowlarr {version or ''}: {n} torrent indexers enabled", version=version
        )

    def _blocked(self) -> dict[int, str]:
        """Indexers Prowlarr skips right now after failures. Says nothing about a tracker's announce server."""
        out: dict[int, str] = {}
        for s in self._list("/indexerstatus", "indexer status"):
            i = to_int(s.get("indexerId"))
            if i is not None:
                till = parse_dt(s.get("disabledTill"))
                until = f" until {till:%Y-%m-%d %H:%M} UTC" if till else ""
                out[i] = f"Prowlarr has switched it off after errors{until}"
        return out

    def indexers(self) -> list[IndexerInfo]:
        blocked = self._blocked()
        out = []
        for x in self._list("/indexer", "indexer list"):
            i = to_int(x.get("id"))
            if i is None:
                raise ProtocolError(f"{self.service}: an indexer without id", service=self.service)
            fields = {
                str(f.get("name", "")).lower(): f.get("value") for f in x.get("fields") or [] if isinstance(f, dict)
            }
            self._known[i] = _Known(
                query_limit=(to_int(fields.get("basesettings.querylimit")) or 0) > 0,
                only_freeleech=any(
                    v is True and re.sub(r"[^a-z]", "", k.rsplit(".", 1)[-1]) in _FREELEECH for k, v in fields.items()
                ),
            )
            urls = [fields.get("baseurl"), *(x.get("indexerUrls") or [])]
            out.append(
                IndexerInfo(
                    id=i,
                    name=str(x.get("name") or i),
                    enabled=x.get("enable") is True and x.get("supportsSearch") is not False,
                    torrents=x.get("protocol") == "torrent",
                    hosts=tuple(dict.fromkeys(h for h in map(_host, urls) if h)),
                    healthy=i not in blocked,
                    problem=blocked.get(i),
                )
            )
        return sorted(out, key=lambda i: i.id)

    def search(
        self, indexer_id: int, query: str, *, limit: int = SEARCH_LIMIT, timeout_s: float | None = None
    ) -> SearchAnswer:
        usual = self.config.timeout_s
        self._http.client.timeout = build_timeout(usual if timeout_s is None else min(usual, timeout_s))
        try:
            return self._answer(indexer_id, query, limit)
        finally:
            self._http.client.timeout = build_timeout(usual)

    def _answer(self, indexer_id: int, query: str, limit: int) -> SearchAnswer:
        query = " ".join(query.split())
        if not query:  # would list the newest releases
            return SearchAnswer(SearchStatus.FAILED, error="nothing to search for")
        try:
            if indexer_id not in self._known:
                self.indexers()
            # the pause comes first: many servers close a connection that was idle for 5 s, just when the search would
            # be sent on it. /history may be repeated, the search may not
            self._pause(indexer_id)
            before = max((to_int(r.get("id")) or 0 for r in self._history(indexer_id)), default=0)
            try:
                answer = self._search(indexer_id, query, limit, before)
            finally:
                self._searched[indexer_id] = self._clock()
        except IntegrationError as exc:
            return SearchAnswer(SearchStatus.FAILED, error=str(exc)[:300])
        log.debug("%s: indexer %d: %s, %d results", self.service, indexer_id, answer.status, len(answer.results))
        return answer

    def _pause(self, indexer_id: int) -> None:
        last = self._searched.get(indexer_id)
        wait = SPACING_S - (self._clock() - last) if last is not None else 0.0
        if wait > 0:
            self._sleep(wait)

    def _search(self, indexer_id: int, query: str, limit: int, before: int) -> SearchAnswer:
        params = {"type": "search", "query": query, "indexerIds": indexer_id, "limit": limit}
        resp = self._http.request("GET", f"{API}/search", idempotent=True, retry=ONCE, params=params)
        if resp.status_code == 400:  # "all selected indexers being unavailable"
            return SearchAnswer(SearchStatus.INDEXER_DOWN, error="the indexer is switched off in Prowlarr")
        data = self._http.expect_json(resp)
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise ProtocolError(f"{self.service}: unexpected search answer", service=self.service)
        rows = [x for x in data if to_int(x.get("indexerId")) == indexer_id]
        down, known = SearchStatus.INDEXER_DOWN, self._known.get(indexer_id)
        record = self._record(indexer_id, query, before)
        if record is None:
            if known is not None and known.query_limit:
                return SearchAnswer(
                    SearchStatus.LIMIT, error="Prowlarr did not ask the indexer: its query limit is used up"
                )
            return SearchAnswer(down, error="Prowlarr has no record of asking the indexer (failed login or no answer?)")
        ok, delivered = record
        if not ok:
            return SearchAnswer(down, error="the indexer answered with an error")
        if delivered is None or (delivered > 0) != (len(rows) > 0):
            return SearchAnswer(down, error="Prowlarr's answer and its own record of the search disagree")
        if indexer_id in self._blocked():
            return SearchAnswer(down, error="the indexer failed during the search")
        # ``delivered`` counts before Prowlarr's own filtering, which can hide that a page was full
        cut = delivered != len(rows) and looks_cut_off(delivered, None, limit)
        hidden = known is None or known.only_freeleech
        return SearchAnswer(SearchStatus.OK, tuple(map(_result, rows)), complete=not cut and not hidden)

    # ----------------------------------------------------------------------------------------- history
    def _history(self, indexer_id: int) -> list[dict[str, Any]]:
        data = self._get(
            "/history",
            {
                "page": 1,
                "pageSize": HISTORY_PAGE,
                "sortKey": "date",
                "sortDirection": "descending",
                "eventType": HISTORY_QUERY,
                "indexerIds": indexer_id,
            },
        )
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            raise ProtocolError(f"{self.service}: unexpected history answer", service=self.service)
        return [r for r in records if isinstance(r, dict) and to_int(r.get("indexerId")) == indexer_id]

    def _record(self, indexer_id: int, query: str, before: int) -> tuple[bool, int | None] | None:
        """(successful, results the indexer delivered) from the history records this search has left; None = none."""
        for wait in CONFIRM_WAITS_S:
            if wait:
                self._sleep(wait)
            mine = []
            for r in self._history(indexer_id):
                data = {str(k).lower(): v for k, v in (r.get("data") or {}).items()}
                same = " ".join(str(data.get("query", "")).split()).casefold() == query.casefold()
                if (to_int(r.get("id")) or 0) > before and r.get("eventType") == "indexerQuery" and same:
                    mine.append((r.get("successful") is True, to_int(data.get("queryresults"))))
            if mine:
                counts = [n for _, n in mine if n is not None]
                return all(ok for ok, _ in mine), sum(counts) if len(counts) == len(mine) else None
        return None


def _host(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        return (urlsplit(url if "://" in url else f"https://{url}").hostname or "").lower() or None
    except ValueError:
        return None


def _result(x: dict[str, Any]) -> SearchResult:
    size, seeders = to_int(x.get("size")), to_int(x.get("seeders"))
    return SearchResult(
        title=str(x.get("title") or ""),
        size_bytes=size if size is not None and size > 0 else None,
        info_hash=clean_hash(x.get("infoHash")),
        seeders=seeders if seeders is not None and seeders >= 0 else None,
    )

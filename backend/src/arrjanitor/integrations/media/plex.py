"""Plex Media Server client (read-only): which library files does Plex currently list?

Token only in the ``X-Plex-Token`` header (never in a URL, message or log); ``Accept: application/json``
(Plex answers XML otherwise); no redirects. Shapes verified against sanitized real Plex 1.43.5 responses:
``/identity`` -> ``MediaContainer.version``; ``/library/sections`` -> ``MediaContainer.Directory[]`` with ``key``
(string), ``type`` ("movie" | "show" | "artist" | "photo"), ``title``; ``/library/sections/{key}/all?type=1|4``
-> ``MediaContainer{size, totalSize, offset, Metadata[]}``, ``Metadata[].Media[].Part[]{file, size(int)}``.

A listing is all-or-nothing: any failed page, a library that changes while it is being paged (totalSize moves,
duplicate or missing items) or a malformed page fails the whole call, because a silently incomplete listing
could make a file Plex still serves look unused.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx

from arrjanitor.contracts.errors import IntegrationError, ProtocolError
from arrjanitor.contracts.models import (
    ConnectionTestResult,
    MediaServerConfig,
    MediaServerFile,
    MediaServerKind,
    MediaType,
    normalize_path,
)

from ..common import to_int
from ..diagnose import explain
from ..http import BaseUrl, HttpSession, RetryPolicy, parse_base_url

log = logging.getLogger("arrjanitor.integrations.plex")

PAGE_SIZE = 1000
SECTION_TYPES = {"movie": (1, MediaType.MOVIE), "show": (4, MediaType.EPISODE)}
CLIENT_ID = "arrjanitor"


class PlexClient:
    """Implements arrjanitor.contracts.media_server.MediaServerClient."""

    def __init__(
        self,
        config: MediaServerConfig,
        *,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self.config = config
        self.service = f"Plex '{config.name}'"
        self._page_size = max(1, page_size)
        self._config_error: IntegrationError | None = None
        try:
            base = parse_base_url(config.url)
        except ProtocolError as exc:
            self._config_error = ProtocolError(f"{self.service}: {exc}", service=self.service)
            base = BaseUrl("http://invalid.invalid", None, None)
        if not config.token:
            self._config_error = self._config_error or ProtocolError(
                f"{self.service}: token is not set", service=self.service
            )
        kwargs: dict[str, Any] = {"sleep": sleep} if sleep is not None else {}
        self._http = HttpSession(
            service=self.service,
            base=base,
            timeout_s=config.timeout_s,
            verify_tls=config.verify_tls,
            headers={
                "X-Plex-Token": config.token or "",
                "Accept": "application/json",
                "X-Plex-Product": "ArrJanitor",
                "X-Plex-Client-Identifier": CLIENT_ID,
            },
            retry=retry,
            transport=transport,
            **kwargs,
        )

    @property
    def kind(self) -> MediaServerKind:
        return MediaServerKind.PLEX

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> PlexClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --------------------------------------------------------------------------------------------- http
    def _get(self, path: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        if self._config_error is not None:
            raise self._config_error
        resp = self._http.request("GET", path, idempotent=True, params=params, headers=headers)
        data = self._http.expect_json(resp)
        mc = data.get("MediaContainer") if isinstance(data, dict) else None
        if not isinstance(mc, dict):
            raise ProtocolError(
                f"{self.service}: unexpected response (no MediaContainer; not Plex?)", service=self.service
            )
        return mc

    # ------------------------------------------------------------------------------------------- public
    def test_connection(self) -> ConnectionTestResult:
        try:
            version = str(self._get("/identity").get("version") or "").strip() or None
            sections = self.sections()
        except IntegrationError as exc:
            msg = explain("Plex", exc, base_url=self._http.base.base, timeout_s=self.config.timeout_s)
            return ConnectionTestResult(ok=False, message=msg)
        n = sum(1 for s in sections if s.get("type") in SECTION_TYPES)
        return ConnectionTestResult(
            ok=True, message=f"Plex {version or '(unknown version)'}, {n} movie/show libraries", version=version
        )

    def sections(self) -> list[dict[str, Any]]:
        mc = self._get("/library/sections")
        dirs = mc.get("Directory", [])
        if not isinstance(dirs, list):
            raise ProtocolError(f"{self.service}: unexpected library list", service=self.service)
        return [d for d in dirs if isinstance(d, dict)]

    def list_files(self) -> list[MediaServerFile]:
        out: list[MediaServerFile] = []
        for sec in self.sections():
            stype = sec.get("type")
            if stype not in SECTION_TYPES or sec.get("key") in (None, ""):
                continue
            out.extend(self._section_files(sec))
        log.info("%s: %d files listed", self.service, len(out))
        return out

    def _section_files(self, sec: dict[str, Any]) -> list[MediaServerFile]:
        key = str(sec["key"])
        title = str(sec.get("title") or key)
        type_num, media_type = SECTION_TYPES[str(sec["type"])]
        files: list[MediaServerFile] = []
        seen: set[str] = set()
        start = 0
        first_total: int | None = None
        while True:
            mc = self._get(
                f"/library/sections/{key}/all",
                params={"type": type_num},
                headers={"X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(self._page_size)},
            )
            total = to_int(mc.get("totalSize"))
            size = to_int(mc.get("size"))
            meta = mc.get("Metadata", [])
            if total is None or size is None or not isinstance(meta, list) or size != len(meta):
                raise ProtocolError(f"{self.service}: malformed page of library '{title}'", service=self.service)
            if first_total is None:
                first_total = total
            elif total != first_total:
                raise ProtocolError(
                    f"{self.service}: library '{title}' changed while it was being listed", service=self.service
                )
            for item in meta:
                if not isinstance(item, dict):
                    raise ProtocolError(f"{self.service}: malformed item in library '{title}'", service=self.service)
                rk = str(item.get("ratingKey") or "")
                if not rk or rk in seen:
                    raise ProtocolError(
                        f"{self.service}: library '{title}' changed while it was being listed", service=self.service
                    )
                seen.add(rk)
                files.extend(self._item_files(item, rk, title, media_type))
            start += size
            if start >= total:
                break
            if size == 0:
                raise ProtocolError(
                    f"{self.service}: library '{title}' returned an empty page before the end", service=self.service
                )
        if len(seen) != first_total:
            raise ProtocolError(f"{self.service}: library '{title}' listing incomplete", service=self.service)
        return files

    def _item_files(self, item: dict[str, Any], rk: str, library: str, media_type: MediaType) -> list[MediaServerFile]:
        if media_type is MediaType.EPISODE:
            season = to_int(item.get("parentIndex"))
            number = to_int(item.get("index"))
            se = f"S{season:02d}E{number:02d}" if season is not None and number is not None else "S??E??"
            show = str(item.get("grandparentTitle") or "?")
            ep_title = str(item.get("title") or "").strip()
            item_title = f"{show} - {se}" + (f" - {ep_title}" if ep_title else "")
        else:
            year = to_int(item.get("year"))
            name = str(item.get("title") or rk)
            item_title = f"{name} ({year})" if year else name
        out = []
        for media in item.get("Media") or []:
            if not isinstance(media, dict):
                continue
            for part in media.get("Part") or []:
                if not isinstance(part, dict):
                    continue
                path = normalize_path(part.get("file") if isinstance(part.get("file"), str) else None)
                if not path:
                    continue
                out.append(
                    MediaServerFile(
                        path=path,
                        size_bytes=to_int(part.get("size")),
                        item_key=rk,
                        item_title=item_title,
                        library=library,
                        media_type=media_type,
                    )
                )
        return out

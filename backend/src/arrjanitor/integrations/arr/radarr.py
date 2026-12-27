"""Radarr v5/v6/v7 (API v3) client."""

from __future__ import annotations

from collections.abc import Mapping

from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.contracts.models import ArrKind, LibraryItem, MediaRef, MediaType

from .base import API, ArrClientBase
from .parse import parse_radarr_library


class RadarrClient(ArrClientBase):
    KIND = ArrKind.RADARR
    APP_NAME = "Radarr"
    MEDIA_TYPE = MediaType.MOVIE
    MIN_MAJOR = 5
    QUEUE_UNKNOWN_PARAM = "includeUnknownMovieItems"

    def fetch_library(self) -> Mapping[MediaRef, LibraryItem]:
        movies = self._get_json(f"{API}/movie")
        if not isinstance(movies, list):
            raise ProtocolError(f"{self.service}: unexpected movie response", service=self.service)
        return parse_radarr_library(self.config.id, movies)

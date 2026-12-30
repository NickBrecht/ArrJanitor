"""How old is what a run knows about the library when it removes something? Every request and every removal the mocks
get, with its time."""

from __future__ import annotations

import time
from typing import Any

from .harness import Stack


class Timeline:
    """Records from its creation on. Arrs and Plex are read once per run (SPEC 7), so the time from their last answer to
    the first removal is the time in which a change in the library goes unnoticed."""

    def __init__(self, s: Stack):
        self.s, self.seen = s, []
        hub = s.mocks.hub
        self._request, self._call = hub.log_request, hub.record_call
        hub.log_request, hub.record_call = self._on_request, self._on_call

    def _on_request(self, name: str, entry: dict[str, Any]) -> None:
        self.seen.append((time.monotonic(), name, "read"))
        self._request(name, entry)

    def _on_call(self, name: str, method: str, params: Any) -> None:
        if "remove" in method or "delete" in method:
            self.seen.append((time.monotonic(), name, "remove"))
        self._call(name, method, params)

    def forget(self) -> None:
        self.seen.clear()

    def names(self) -> set[str]:
        """Who was asked anything."""
        return {name for _, name, _ in self.seen}

    def gap(self) -> float:
        """Seconds from the last read of the library before the first removal to that removal."""
        first = next(t for t, _, what in self.seen if what == "remove")
        library = {*self.s.world.instances, *(p.name for p in self.s.world.plex)}
        return first - max(t for t, name, _ in self.seen if name in library and t < first)

    def before_removal(self) -> set[str]:
        """Who was asked before the first removal."""
        first = next(t for t, _, what in self.seen if what == "remove")
        return {name for t, name, _ in self.seen if t < first}

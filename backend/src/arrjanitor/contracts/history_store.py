"""HistoryStateStore: lets an ArrClient persist its incremental-history state across restarts (SPEC 4.5).

The runner passes one to ``integrations.factory.make_arr_client(config, history_store=store)``. Integrations owns
the blob format (versioned; it must embed whatever identifies the config it belongs to, e.g. the cache-key digest,
and ignore a blob that does not match or cannot be decoded, falling back to a full read). The store is keyed by
instance id; the row is deleted with the instance. Blobs hold history events (titles, paths), never secrets.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class HistoryStateStore(Protocol):
    def load(self, instance_id: int) -> bytes | None:
        """The last saved blob, or None. Never raises."""
        ...

    def save(self, instance_id: int, blob: bytes) -> None:
        """Remember ``blob`` (committed with the run's other source state). Call only after a successful,
        consistent history read; at most a few MB per instance."""
        ...


class MemoryHistoryStore:
    """In-memory store for tests and fakes."""

    def __init__(self) -> None:
        self.blobs: dict[int, bytes] = {}

    def load(self, instance_id: int) -> bytes | None:
        return self.blobs.get(instance_id)

    def save(self, instance_id: int, blob: bytes) -> None:
        self.blobs[instance_id] = bytes(blob)

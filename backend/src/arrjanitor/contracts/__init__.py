"""Shared contracts between the layers (SPEC section 4). Change them together with SPEC, the fakes and the tests.

Everything here is plain stdlib (dataclasses, enums, Protocols). No HTTP, no DB, no pydantic.
- ``models``          domain value types exchanged between the integrations, the engine and the API layer
- ``arr``             ArrClient protocol (Sonarr/Radarr v3)  -> implemented in ``arrjanitor.integrations``
- ``download_client`` DownloadClientAdapter protocol         -> implemented in ``arrjanitor.integrations``
- ``media_server``    MediaServerClient protocol (Plex)      -> implemented in ``arrjanitor.integrations``
- ``tracker_messages`` sanitising and comparing tracker messages (SPEC 5.7)
- ``history_store``   HistoryStateStore protocol (persisted arr history state) -> provided by the runner
- ``engine``          Engine entrypoint protocol + result types -> implemented in ``arrjanitor.engine``
- ``errors``          exception hierarchy adapters must raise
- ``testing``         in-memory fakes of the protocols for unit tests
"""

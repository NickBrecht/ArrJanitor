"""Download-client adapters implementing ``arrjanitor.contracts.download_client.DownloadClientAdapter``."""

from .deluge import DelugeAdapter
from .qbittorrent import QBittorrentAdapter
from .transmission import TransmissionAdapter

__all__ = ["DelugeAdapter", "QBittorrentAdapter", "TransmissionAdapter"]

"""Process configuration from environment variables (SPEC section 11). Runtime settings live in the DB."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class EnvConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ARRJANITOR_", extra="ignore")

    config_dir: Path = Field(default=Path("/config"))
    host: str = "0.0.0.0"  # noqa: S104 - container default; dev uses 127.0.0.1
    port: int = 8484
    log_level: str = "info"
    log_format: str = "text"  # "text" | "json": the container output (SPEC 11.1)
    static_dir: Path | None = None  # default: <package>/web/static if it exists
    secure_cookies: bool = False  # set true behind HTTPS reverse proxy
    scheduler: bool = True  # false disables the background scheduler entirely (tests, debugging)
    # Host names accepted in the Host header besides IP literals and "localhost" (DNS-rebinding guard, SPEC 8.6).
    # Comma separated; "*.example.org" matches subdomains; "*" accepts any host (logged as a warning at startup).
    allowed_hosts: str = ""

    def allowed_host_names(self) -> frozenset[str] | None:
        """Extra allowed host names (lowercase, no trailing dot); None means any host is accepted."""
        names = {h.strip().lower().rstrip(".") for h in self.allowed_hosts.split(",") if h.strip()}
        return None if "*" in names else frozenset(names)

    @property
    def setup_token_path(self) -> Path:
        return self.config_dir / "setup-token"

    @property
    def db_path(self) -> Path:
        return self.config_dir / "arrjanitor.db"

    @property
    def log_dir(self) -> Path:
        return self.config_dir / "logs"

    @property
    def backup_dir(self) -> Path:
        return self.config_dir / "backups"

    def resolved_static_dir(self) -> Path | None:
        if self.static_dir is not None:
            return self.static_dir if self.static_dir.is_dir() else None
        default = Path(__file__).parent / "web" / "static"
        return default if (default / "index.html").is_file() else None


@lru_cache
def get_env_config() -> EnvConfig:
    return EnvConfig()

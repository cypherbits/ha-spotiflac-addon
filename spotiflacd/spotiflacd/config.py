"""Runtime configuration for spotiflacd."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

DEFAULT_SERVICES = (
    "ext:qobuz-web",
    "ext:tidal-web",
    "ext:deezer",
    "ext:amazon",
    "ext:apple-music",
    "ext:beatport",
)
STORAGE_MODES = {"cache", "archive"}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _env_log_level(name: str, default: str = "warning") -> int:
    raw = os.getenv(name)
    value = (raw if raw and raw.strip() else default).strip().lower()
    if value not in LOG_LEVELS:
        allowed = ", ".join(LOG_LEVELS)
        raise ValueError(f"{name} must be one of: {allowed}")
    return LOG_LEVELS[value]


def _env_storage_mode() -> str:
    raw = os.getenv("SPOTIFLACD_STORAGE_MODE", "cache")
    value = raw.strip().lower() or "cache"
    if value not in STORAGE_MODES:
        allowed = ", ".join(sorted(STORAGE_MODES))
        raise ValueError(f"SPOTIFLACD_STORAGE_MODE must be one of: {allowed}")
    return value


def _env_services() -> tuple[str, ...]:
    raw = os.getenv("SPOTIFLACD_SERVICES")
    if raw is None:
        return DEFAULT_SERVICES
    services = tuple(item.strip() for item in raw.split(",") if item.strip())
    return services or DEFAULT_SERVICES


@dataclass(frozen=True)
class Settings:
    """Settings read from ``SPOTIFLACD_*`` environment variables."""

    token: str
    data_dir: Path
    temp_dir: Path
    services: tuple[str, ...]
    lossless_quality: str
    hi_res_quality: str
    session_ttl_seconds: int
    max_sessions: int
    max_wait_seconds: int
    download_timeout_seconds: int
    sync_extensions: bool
    cleanup_interval_seconds: int
    public_url: str | None = None
    mornye_log_level: int = logging.WARNING
    cache_enabled: bool = True
    cache_dir: Path = Path("/data/cache")
    cache_ttl_days: int = 30
    cache_max_gb: float = 20.0
    storage_mode: str = "cache"
    archive_dir: Path = Path("/data/archive")
    archive_index: Path = Path("/data/state/archive.sqlite3")
    progressive_streaming: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        """Build settings from the process environment."""
        token = os.getenv("SPOTIFLACD_TOKEN", "").strip()
        if not token:
            raise ValueError("SPOTIFLACD_TOKEN is required")
        public_url = os.getenv("SPOTIFLACD_PUBLIC_URL", "").strip().rstrip("/") or None
        return cls(
            token=token,
            data_dir=Path(os.getenv("SPOTIFLACD_DATA_DIR", "/data/mornye")),
            temp_dir=Path(os.getenv("SPOTIFLACD_TEMP_DIR", "/tmp/spotiflacd")),
            services=_env_services(),
            lossless_quality=os.getenv("SPOTIFLACD_LOSSLESS_QUALITY", "LOSSLESS").strip(),
            hi_res_quality=os.getenv(
                "SPOTIFLACD_HI_RES_QUALITY", "HI_RES_LOSSLESS"
            ).strip(),
            session_ttl_seconds=_env_int("SPOTIFLACD_SESSION_TTL_SECONDS", 900, 10),
            max_sessions=_env_int("SPOTIFLACD_MAX_SESSIONS", 2, 1),
            max_wait_seconds=_env_int("SPOTIFLACD_MAX_WAIT_SECONDS", 30, 0),
            download_timeout_seconds=_env_int(
                "SPOTIFLACD_DOWNLOAD_TIMEOUT_SECONDS", 300, 1
            ),
            sync_extensions=_env_bool("SPOTIFLACD_SYNC_EXTENSIONS", True),
            cleanup_interval_seconds=_env_int(
                "SPOTIFLACD_CLEANUP_INTERVAL_SECONDS", 60, 1
            ),
            public_url=public_url,
            mornye_log_level=_env_log_level("SPOTIFLACD_MORNYE_LOG_LEVEL"),
            cache_enabled=_env_bool("SPOTIFLACD_CACHE_ENABLED", True),
            cache_dir=Path(os.getenv("SPOTIFLACD_CACHE_DIR", "/data/cache")),
            cache_ttl_days=_env_int("SPOTIFLACD_CACHE_TTL_DAYS", 30, 1),
            cache_max_gb=_env_float("SPOTIFLACD_CACHE_MAX_GB", 20.0, 0.1),
            storage_mode=_env_storage_mode(),
            archive_dir=Path(os.getenv("SPOTIFLACD_ARCHIVE_DIR", "/data/archive")),
            archive_index=Path(
                os.getenv(
                    "SPOTIFLACD_ARCHIVE_INDEX", "/data/state/archive.sqlite3"
                )
            ),
            progressive_streaming=_env_bool(
                "SPOTIFLACD_PROGRESSIVE_STREAMING", False
            ),
        )

    def quality_for(self, requested: str | None) -> str:
        """Translate a catalog quality hint into a Mornye quality tier."""
        if requested is None or requested == "lossless":
            return self.lossless_quality
        if requested == "hi_res":
            return self.hi_res_quality
        raise ValueError(f"Unsupported quality: {requested}")

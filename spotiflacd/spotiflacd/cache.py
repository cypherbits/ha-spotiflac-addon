"""Persistent cache for completed track downloads."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings
from .models import AudioFormatOut

LOGGER = logging.getLogger(__name__)

_METADATA_NAME = "metadata.json"
_SAFE_KEY = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class CacheEntry:
    """A cached audio file and the metadata needed to serve it."""

    file_path: Path
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int


class TrackCache:
    """Store completed tracks by Spotify id and quality tier."""

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self.root = settings.cache_dir

    def prepare(self) -> int:
        """Create the cache root and remove expired or oversized entries."""
        self.root.mkdir(parents=True, exist_ok=True)
        return self.cleanup()

    def _entry_dir(self, track_id: str, quality: str) -> Path:
        track_key = _SAFE_KEY.sub("_", track_id)
        quality_key = _SAFE_KEY.sub("_", quality.lower())
        return self.root / track_key / quality_key

    @staticmethod
    def _metadata_path(entry_dir: Path) -> Path:
        return entry_dir / _METADATA_NAME

    @staticmethod
    def _write_metadata(entry_dir: Path, data: dict[str, Any]) -> None:
        metadata_path = TrackCache._metadata_path(entry_dir)
        temporary = entry_dir / f".{_METADATA_NAME}.tmp"
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, metadata_path)

    def _remove_entry(self, entry_dir: Path) -> None:
        shutil.rmtree(entry_dir, ignore_errors=True)
        parent = entry_dir.parent
        try:
            parent.rmdir()
        except OSError:
            pass

    def _read_entry(
        self, entry_dir: Path
    ) -> tuple[dict[str, Any], CacheEntry] | None:
        metadata_path = self._metadata_path(entry_dir)
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if not isinstance(metadata, dict):
                raise ValueError("metadata is not an object")
            file_name = str(metadata["file"])
            file_path = (entry_dir / file_name).resolve()
            file_path.relative_to(entry_dir.resolve())
            if not file_path.is_file():
                raise FileNotFoundError(file_name)
            size_bytes = int(metadata["size_bytes"])
            if file_path.stat().st_size != size_bytes:
                raise ValueError("cached file size does not match metadata")
            entry = CacheEntry(
                file_path=file_path,
                provider=str(metadata.get("provider") or "cache"),
                audio_format=AudioFormatOut.model_validate(metadata["audio_format"]),
                duration_ms=int(metadata["duration_ms"]),
                size_bytes=size_bytes,
            )
            return metadata, entry
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            self._remove_entry(entry_dir)
            return None

    def get(self, track_id: str, quality: str) -> CacheEntry | None:
        """Return a valid cached entry and refresh its access time."""
        if not self.settings.cache_enabled:
            return None
        entry_dir = self._entry_dir(track_id, quality)
        loaded = self._read_entry(entry_dir)
        if loaded is None:
            return None
        metadata, entry = loaded
        metadata["accessed_at"] = self._clock()
        try:
            self._write_metadata(entry_dir, metadata)
        except OSError:
            LOGGER.debug("Could not refresh cache access time for %s", entry.file_path)
        return entry

    def put(
        self,
        track_id: str,
        quality: str,
        file_path: Path,
        *,
        provider: str,
        audio_format: AudioFormatOut,
        duration_ms: int,
        size_bytes: int,
    ) -> CacheEntry:
        """Move a completed download into the cache and persist its metadata."""
        entry_dir = self._entry_dir(track_id, quality)
        self._remove_entry(entry_dir)
        entry_dir.mkdir(parents=True, exist_ok=True)
        suffix = file_path.suffix.lower()
        if not suffix or not re.fullmatch(r"\.[a-z0-9]+", suffix):
            suffix = ".bin"
        target = entry_dir / f"audio{suffix}"
        try:
            os.replace(file_path, target)
        except OSError:
            shutil.move(str(file_path), str(target))
        now = self._clock()
        metadata = {
            "track_id": track_id,
            "quality": quality,
            "file": target.name,
            "provider": provider,
            "audio_format": audio_format.model_dump(),
            "duration_ms": duration_ms,
            "size_bytes": target.stat().st_size,
            "created_at": now,
            "accessed_at": now,
        }
        try:
            self._write_metadata(entry_dir, metadata)
        except Exception:
            try:
                os.replace(target, file_path)
            except OSError:
                shutil.move(str(target), str(file_path))
            self._remove_entry(entry_dir)
            raise
        return CacheEntry(
            file_path=target,
            provider=provider,
            audio_format=audio_format,
            duration_ms=duration_ms,
            size_bytes=metadata["size_bytes"],
        )

    def cleanup(self) -> int:
        """Remove expired entries and then enforce the configured size limit."""
        if not self.root.is_dir():
            return 0
        now = self._clock()
        max_age = self.settings.cache_ttl_days * 86400
        entries: list[tuple[float, int, Path]] = []
        removed = 0
        for track_dir in list(self.root.iterdir()):
            if not track_dir.is_dir():
                continue
            for entry_dir in list(track_dir.iterdir()):
                if not entry_dir.is_dir():
                    continue
                loaded = self._read_entry(entry_dir)
                if loaded is None:
                    removed += 1
                    continue
                metadata, entry = loaded
                try:
                    accessed_at = float(metadata.get("accessed_at") or 0.0)
                except (TypeError, ValueError):
                    accessed_at = 0.0
                if now - accessed_at > max_age:
                    self._remove_entry(entry_dir)
                    removed += 1
                    continue
                entries.append((accessed_at, entry.size_bytes, entry_dir))

        max_bytes = int(self.settings.cache_max_gb * 1024 * 1024 * 1024)
        total = sum(size for _, size, _ in entries)
        for _, size, entry_dir in sorted(entries, key=lambda item: item[0]):
            if total <= max_bytes:
                break
            self._remove_entry(entry_dir)
            total -= size
            removed += 1
        return removed

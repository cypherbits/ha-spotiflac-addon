"""Permanent, human-readable audio archive with a separate SQLite index."""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path

from .config import Settings
from .models import AudioFormatOut, TrackOut
from .storage import StoredEntry

LOGGER = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_entries (
    track_id TEXT NOT NULL,
    quality TEXT NOT NULL,
    relative_path TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    audio_format TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    title TEXT NOT NULL,
    artists TEXT NOT NULL,
    artist_names TEXT NOT NULL,
    album TEXT NOT NULL,
    album_id TEXT NOT NULL,
    artist_id TEXT NOT NULL,
    release_date TEXT NOT NULL,
    track_number INTEGER NOT NULL,
    disc_number INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (track_id, quality)
)
"""

_ILLEGAL_FILENAME = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')
_WHITESPACE = re.compile(r"\s+")
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_MAX_SEGMENT_BYTES = 120
_MAX_FILENAME_BYTES = 240


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", "ignore").rstrip(" .")


def _sanitize_segment(value: str, fallback: str) -> str:
    text = _ILLEGAL_FILENAME.sub("_", value or "")
    text = _WHITESPACE.sub(" ", text).strip(" .")
    if not text:
        text = fallback
    if text.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        text = f"_{text}"
    return _truncate_utf8(text, _MAX_SEGMENT_BYTES).strip(" .") or fallback


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class ArchiveStore:
    """Keep completed downloads permanently in a readable directory tree."""

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self.root = settings.archive_dir
        self.index_path = settings.archive_index

    def _connect(self) -> sqlite3.Connection:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.index_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def prepare(self) -> None:
        """Create storage roots, initialize the index, and finish pending writes."""
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)
            connection.commit()
            rows = connection.execute(
                "SELECT * FROM archive_entries WHERE status = 'pending'"
            ).fetchall()
            for row in rows:
                path = self._resolve_relative(row["relative_path"])
                if path is not None and self._is_valid(path, int(row["size_bytes"])):
                    connection.execute(
                        "UPDATE archive_entries SET status = 'ready', updated_at = ? "
                        "WHERE track_id = ? AND quality = ?",
                        (self._clock(), row["track_id"], row["quality"]),
                    )
            connection.commit()

    def _resolve_relative(self, relative_path: str) -> Path | None:
        if not relative_path or Path(relative_path).is_absolute():
            return None
        root = self.root.resolve()
        try:
            resolved = (self.root / relative_path).resolve()
        except OSError:
            return None
        if not _is_inside(resolved, root):
            return None
        return resolved

    @staticmethod
    def _is_valid(path: Path, size_bytes: int) -> bool:
        try:
            return path.is_file() and path.stat().st_size == size_bytes
        except OSError:
            return False

    def _entry_from_row(self, row: sqlite3.Row) -> StoredEntry | None:
        path = self._resolve_relative(row["relative_path"])
        if path is None or not self._is_valid(path, int(row["size_bytes"])):
            return None
        try:
            audio_format = AudioFormatOut.model_validate(
                json.loads(row["audio_format"])
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        return StoredEntry(
            file_path=path,
            provider=str(row["provider"]),
            audio_format=audio_format,
            duration_ms=int(row["duration_ms"]),
            size_bytes=int(row["size_bytes"]),
        )

    def _promote_pending(self, connection: sqlite3.Connection, row: sqlite3.Row) -> None:
        if row["status"] == "ready":
            return
        connection.execute(
            "UPDATE archive_entries SET status = 'ready', updated_at = ? "
            "WHERE track_id = ? AND quality = ?",
            (self._clock(), row["track_id"], row["quality"]),
        )
        connection.commit()

    def get(self, track_id: str, quality: str) -> StoredEntry | None:
        """Return a valid archived entry without modifying the audio file."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM archive_entries WHERE track_id = ? AND quality = ?",
                (track_id, quality),
            ).fetchone()
            if row is None:
                return None
            entry = self._entry_from_row(row)
            if entry is None:
                return None
            self._promote_pending(connection, row)
            return entry

    def _quarantine(self, path: Path) -> None:
        quarantine_dir = self.index_path.parent / "quarantine"
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        target = quarantine_dir / f"{int(self._clock())}-{uuid.uuid4().hex[:8]}-{path.name}"
        shutil.move(str(path), str(target))
        LOGGER.warning("Moved invalid archived file to %s", target)

    def _relative_path(
        self,
        connection: sqlite3.Connection,
        track_id: str,
        quality: str,
        suffix: str,
        track: TrackOut | None,
    ) -> str:
        if track is None:
            artist = "Unknown Artist"
            album = "Unknown Album"
            title = "Unknown Title"
            release_year = ""
            track_number = 0
            disc_number = 1
        else:
            artist = (track.artist_names[0] if track.artist_names else track.artists)
            artist = artist or "Unknown Artist"
            album = track.album or "Unknown Album"
            title = track.title or "Unknown Title"
            release_year = (
                track.release_date[:4] if len(track.release_date) >= 4 else ""
            )
            track_number = max(0, track.track_number)
            disc_number = max(1, track.disc_number)

        album_folder = f"{album} ({release_year})" if release_year.isdigit() else album
        folders = [
            _sanitize_segment(artist, "Unknown Artist"),
            _sanitize_segment(album_folder, "Unknown Album"),
        ]
        if disc_number > 1:
            folders.append(f"Disc {disc_number}")

        if track_number:
            prefix = (
                f"{disc_number}-{track_number:02d}"
                if disc_number > 1
                else f"{track_number:02d}"
            )
            base = f"{prefix} - {title}"
        else:
            base = title

        safe_track_id = _truncate_utf8(
            _sanitize_segment(track_id, "track"), 80
        ).strip(" .") or "track"
        quality_label = _truncate_utf8(
            _sanitize_segment(quality.lower().replace("_", "-"), "quality"), 48
        ).strip(" .") or "quality"
        marker = f" [{safe_track_id}] [{quality_label}]"
        relative_suffix = len(marker.encode("utf-8")) + len(suffix.encode("utf-8"))
        available = max(40, _MAX_FILENAME_BYTES - relative_suffix)
        base = _sanitize_segment(base, "Unknown Title")
        base = _truncate_utf8(base, available).strip(" .") or "Unknown Title"
        filename = f"{base}{marker}{suffix}"

        candidate = "/".join([*folders, filename])
        counter = 2
        while (
            connection.execute(
                "SELECT 1 FROM archive_entries WHERE relative_path = ?", (candidate,)
            ).fetchone()
            is not None
            or (self.root / candidate).exists()
        ):
            counter_suffix = f" ({counter})"
            shortened = _truncate_utf8(
                base, max(20, available - len(counter_suffix))
            ).strip(" .")
            candidate = "/".join(
                [*folders, f"{shortened}{marker}{counter_suffix}{suffix}"]
            )
            counter += 1
        return candidate

    @staticmethod
    def _move_into_place(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
        except BaseException:
            with suppress(OSError):
                temporary.unlink()
            raise
        with suppress(OSError):
            source.unlink()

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
        track: TrackOut | None = None,
    ) -> StoredEntry:
        """Move a completed download into the archive and index its path."""
        suffix = file_path.suffix.lower()
        if not suffix or not re.fullmatch(r"\.[a-z0-9]+", suffix):
            suffix = ".bin"
        with closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)
            existing = connection.execute(
                "SELECT * FROM archive_entries WHERE track_id = ? AND quality = ?",
                (track_id, quality),
            ).fetchone()
            if existing is not None:
                entry = self._entry_from_row(existing)
                if entry is not None:
                    self._promote_pending(connection, existing)
                    return entry
                existing_path = self._resolve_relative(existing["relative_path"])
                if existing_path is not None and existing_path.exists():
                    self._quarantine(existing_path)
                connection.execute(
                    "DELETE FROM archive_entries WHERE track_id = ? AND quality = ?",
                    (track_id, quality),
                )
                connection.commit()

            relative_path = self._relative_path(
                connection, track_id, quality, suffix, track
            )
            target = self.root / relative_path
            now = self._clock()
            connection.execute(
                "INSERT INTO archive_entries ("
                "track_id, quality, relative_path, provider, audio_format, "
                "duration_ms, size_bytes, title, artists, artist_names, album, "
                "album_id, artist_id, release_date, track_number, disc_number, "
                "created_at, updated_at, status"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                (
                    track_id,
                    quality,
                    relative_path,
                    provider,
                    audio_format.model_dump_json(),
                    duration_ms,
                    size_bytes,
                    track.title if track else "",
                    track.artists if track else "",
                    json.dumps(track.artist_names if track else [], ensure_ascii=False),
                    track.album if track else "",
                    track.album_id if track else "",
                    track.artist_id if track else "",
                    track.release_date if track else "",
                    track.track_number if track else 0,
                    track.disc_number if track else 1,
                    now,
                    now,
                ),
            )
            connection.commit()
            try:
                self._move_into_place(file_path, target)
            except BaseException:
                connection.execute(
                    "DELETE FROM archive_entries WHERE track_id = ? AND quality = ? "
                    "AND status = 'pending'",
                    (track_id, quality),
                )
                connection.commit()
                raise
            try:
                connection.execute(
                    "UPDATE archive_entries SET status = 'ready', updated_at = ? "
                    "WHERE track_id = ? AND quality = ?",
                    (self._clock(), track_id, quality),
                )
                connection.commit()
            except sqlite3.Error as exc:
                LOGGER.warning(
                    "Archived %s but could not finalize its index entry: %s",
                    target,
                    exc,
                )
            return StoredEntry(
                file_path=target,
                provider=provider,
                audio_format=audio_format,
                duration_ms=duration_ms,
                size_bytes=size_bytes,
            )

    def cleanup(self, protected: set[Path] | None = None) -> int:
        """Archive entries are never removed automatically."""
        del protected
        return 0

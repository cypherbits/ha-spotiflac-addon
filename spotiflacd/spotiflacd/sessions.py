"""Playback session lifecycle and temporary audio storage."""

from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .archive import ArchiveStore
from .cache import TrackCache
from .config import Settings
from .engine import MornyeEngine
from .errors import SessionBusyError, SessionCapacityError, SessionNotFoundError
from .metadata import MetadataService, clean_spotify_id
from .models import AudioFormatOut, TrackOut
from .storage import StoredEntry

LOGGER = logging.getLogger(__name__)

_WAIT_POLL_SECONDS = 0.1
_ARCHIVE_METADATA_TIMEOUT_SECONDS = 10

_LOSSLESS_CODECS = {
    "flac",
    "alac",
    "wavpack",
    "ape",
    "tta",
}


def _is_lossless(audio_format: AudioFormatOut) -> bool:
    codec = audio_format.codec.lower()
    return codec in _LOSSLESS_CODECS or codec.startswith("pcm_")


@dataclass
class Session:
    """One ready-to-stream audio file owned by the sidecar."""

    session_id: str
    track_id: str
    directory: Path | None
    file_path: Path
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int
    created_at: float
    expires_at: float
    requests: int = 0
    cached: bool = False
    active_streams: int = 0

    def is_expired(self, now: float) -> bool:
        """Return whether an idle session passed its expiry timestamp."""
        return self.active_streams == 0 and now >= self.expires_at


class SessionManager:
    """Create, serve, expire, and clean up buffered track sessions."""

    def __init__(
        self,
        settings: Settings,
        engine: MornyeEngine,
        *,
        metadata: MetadataService | None = None,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.metadata = metadata
        self._clock = clock
        self._id_factory = id_factory or (lambda: secrets.token_urlsafe(24))
        self._semaphore = asyncio.Semaphore(settings.max_sessions)
        self._sessions: dict[str, Session] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        archive_mode = settings.storage_mode == "archive"
        self.archive = ArchiveStore(settings, clock=clock) if archive_mode else None
        self.cache = (
            TrackCache(settings, clock=clock)
            if not archive_mode and settings.cache_enabled
            else None
        )

    @property
    def active_count(self) -> int:
        """Return the number of sessions holding a slot."""
        return len(self._sessions)

    def list_active(self) -> list[Session]:
        """Return snapshots of all active sessions."""
        return list(self._sessions.values())

    async def prepare_storage(self) -> None:
        """Create storage roots and remove stale session directories."""
        self.settings.temp_dir.mkdir(parents=True, exist_ok=True)
        removed = await asyncio.to_thread(self._remove_orphans_sync)
        if removed:
            LOGGER.info("Removed %d orphaned session directories", removed)
        if self.archive is not None:
            await asyncio.to_thread(self.archive.prepare)
        elif self.cache is not None:
            removed_cache = await asyncio.to_thread(self.cache.prepare)
            if removed_cache:
                LOGGER.info("Removed %d expired or oversized cache entries", removed_cache)

    def _remove_orphans_sync(self) -> int:
        count = 0
        root = self.settings.temp_dir.resolve()
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                count += 1
        return count

    def _key_lock(self, key: str) -> asyncio.Lock:
        lock = self._key_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._key_locks[key] = lock
        return lock

    async def create(
        self,
        track_id: str,
        quality: str | None = None,
        services: list[str] | None = None,
    ) -> Session:
        """Download a track into a new session and return it when ready."""
        cleaned = clean_spotify_id(track_id, "track")
        quality_tier = self.settings.quality_for(quality)
        selected_services = tuple(services) if services else self.settings.services
        await self.cleanup_expired()
        await self._acquire_slot()
        session_id = self._id_factory()
        session_dir: Path | None = None
        try:
            async with self._key_lock(f"{cleaned}:{quality_tier}"):
                stored = None
                if self.cache is not None:
                    stored = await asyncio.to_thread(
                        self.cache.get, cleaned, quality_tier
                    )
                elif self.archive is not None:
                    stored = await asyncio.to_thread(
                        self.archive.get, cleaned, quality_tier
                    )
                if stored is not None:
                    session = self._make_session(
                        session_id,
                        cleaned,
                        stored,
                        directory=None,
                        cached=True,
                    )
                    self._sessions[session_id] = session
                    self._log_ready(session)
                    return session

                session_dir = self.settings.temp_dir / session_id
                session_dir.mkdir(parents=True, exist_ok=False)
                outcome = await self.engine.download_track(
                    f"https://open.spotify.com/track/{cleaned}",
                    quality_tier,
                    selected_services,
                    session_dir,
                )
                file_path = outcome.file_path
                provider = outcome.provider
                audio_format = outcome.audio_format
                duration_ms = outcome.duration_ms
                size_bytes = outcome.size_bytes
                session_directory: Path | None = session_dir
                if self.cache is not None and _is_lossless(outcome.audio_format):
                    try:
                        entry = await asyncio.to_thread(
                            self.cache.put,
                            cleaned,
                            quality_tier,
                            outcome.file_path,
                            provider=outcome.provider,
                            audio_format=outcome.audio_format,
                            duration_ms=outcome.duration_ms,
                            size_bytes=outcome.size_bytes,
                        )
                    except Exception as exc:  # noqa: BLE001 - cache must not break playback
                        LOGGER.warning("Could not store completed track in cache: %s", exc)
                    else:
                        file_path = entry.file_path
                        provider = entry.provider
                        audio_format = entry.audio_format
                        duration_ms = entry.duration_ms
                        size_bytes = entry.size_bytes
                        session_directory = None
                        await asyncio.to_thread(shutil.rmtree, session_dir, True)
                elif self.archive is not None and _is_lossless(outcome.audio_format):
                    try:
                        track_info = await self._archive_track_info(cleaned)
                        entry = await asyncio.to_thread(
                            self.archive.put,
                            cleaned,
                            quality_tier,
                            outcome.file_path,
                            provider=outcome.provider,
                            audio_format=outcome.audio_format,
                            duration_ms=outcome.duration_ms,
                            size_bytes=outcome.size_bytes,
                            track=track_info,
                        )
                    except Exception as exc:  # noqa: BLE001 - archive must not break playback
                        LOGGER.warning(
                            "Could not store completed track in archive: %s", exc
                        )
                    else:
                        file_path = entry.file_path
                        provider = entry.provider
                        audio_format = entry.audio_format
                        duration_ms = entry.duration_ms
                        size_bytes = entry.size_bytes
                        session_directory = None
                        await asyncio.to_thread(shutil.rmtree, session_dir, True)
                elif self.archive is not None or self.cache is not None:
                    LOGGER.info(
                        "Not persisting track %s: codec %s is not lossless",
                        cleaned,
                        outcome.audio_format.codec,
                    )
                now = self._clock()
                session = Session(
                    session_id=session_id,
                    track_id=cleaned,
                    directory=session_directory,
                    file_path=file_path,
                    provider=provider,
                    audio_format=audio_format,
                    duration_ms=duration_ms,
                    size_bytes=size_bytes,
                    created_at=now,
                    expires_at=now + self.settings.session_ttl_seconds,
                    cached=False,
                )
        except BaseException:
            self._semaphore.release()
            if session_dir is not None:
                await asyncio.to_thread(shutil.rmtree, session_dir, True)
            raise
        self._sessions[session_id] = session
        self._log_ready(session)
        return session

    async def _archive_track_info(self, track_id: str) -> TrackOut | None:
        if self.metadata is None:
            return None
        try:
            return await asyncio.wait_for(
                self.metadata.track(track_id),
                timeout=_ARCHIVE_METADATA_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - fallback names keep playback working
            detail = str(exc).strip() or type(exc).__name__
            LOGGER.warning(
                "Could not resolve metadata for archived track %s; "
                "using fallback names: %s",
                track_id,
                detail,
            )
            return None

    def _make_session(
        self,
        session_id: str,
        track_id: str,
        entry: StoredEntry,
        *,
        directory: Path | None,
        cached: bool,
    ) -> Session:
        now = self._clock()
        return Session(
            session_id=session_id,
            track_id=track_id,
            directory=directory,
            file_path=entry.file_path,
            provider=entry.provider,
            audio_format=entry.audio_format,
            duration_ms=entry.duration_ms,
            size_bytes=entry.size_bytes,
            created_at=now,
            expires_at=now + self.settings.session_ttl_seconds,
            cached=cached,
        )

    @staticmethod
    def _log_ready(session: Session) -> None:
        suffix = " (stored entry reused)" if session.cached else ""
        LOGGER.info(
            "Session %s ready%s: track=%s provider=%s codec=%s duration_ms=%d size=%d",
            session.session_id,
            suffix,
            session.track_id,
            session.provider,
            session.audio_format.codec,
            session.duration_ms,
            session.size_bytes,
        )

    def touch(self, session: Session) -> None:
        """Refresh the idle expiry of a session that is being served."""
        session.expires_at = self._clock() + self.settings.session_ttl_seconds

    def begin_stream(self, session: Session) -> None:
        """Mark a response body as actively streaming for this session."""
        session.active_streams += 1

    def end_stream(self, session: Session) -> None:
        """Mark one active response body as finished."""
        session.active_streams = max(0, session.active_streams - 1)

    def _log_capacity(self) -> None:
        now = self._clock()
        summary = ", ".join(
            f"{session.session_id[:8]}(track={session.track_id},"
            f"age={int(now - session.created_at)}s,"
            f"requests={session.requests},active={session.active_streams})"
            for session in self._sessions.values()
        )
        LOGGER.warning(
            "No playback session slot available; active sessions: %s",
            summary or "none",
        )

    async def _acquire_slot(self) -> None:
        timeout = self.settings.max_wait_seconds
        if timeout == 0:
            if self._semaphore.locked():
                self._log_capacity()
                raise SessionCapacityError("All playback sessions are busy")
            await self._semaphore.acquire()
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                self._log_capacity()
                raise SessionCapacityError(
                    "All playback sessions stayed busy past the wait timeout"
                )
            try:
                await asyncio.wait_for(
                    self._semaphore.acquire(),
                    timeout=min(remaining, _WAIT_POLL_SECONDS),
                )
                return
            except TimeoutError:
                await self.cleanup_expired()

    async def get(self, session_id: str) -> Session:
        """Return an active session or raise when it is missing or expired."""
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError("Playback session not found")
        if session.is_expired(self._clock()):
            await self.delete(session_id)
            raise SessionNotFoundError("Playback session has expired")
        return session

    async def delete(self, session_id: str, *, force: bool = False) -> None:
        """Close a session, release its slot, and remove its temporary files."""
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError("Playback session not found")
        if session.active_streams > 0 and not force:
            raise SessionBusyError(
                "Playback session is still serving an active stream"
            )
        self._sessions.pop(session_id, None)
        self._semaphore.release()
        if session.directory is not None:
            await asyncio.to_thread(shutil.rmtree, session.directory, True)
        LOGGER.info(
            "Session %s closed%s",
            session_id,
            " (stored file retained)" if session.directory is None else "",
        )

    async def cleanup_cache(self) -> int:
        """Remove expired or oversized cached tracks, sparing active sessions."""
        if self.archive is not None or self.cache is None:
            return 0
        protected = {
            session.file_path.resolve()
            for session in self._sessions.values()
            if session.directory is None
        }
        removed = await asyncio.to_thread(self.cache.cleanup, protected)
        if removed:
            LOGGER.info("Removed %d expired or oversized cache entries", removed)
        return removed

    async def cleanup_expired(self) -> int:
        """Close every idle session whose expiry has passed."""
        now = self._clock()
        expired = [
            session_id
            for session_id, session in list(self._sessions.items())
            if session.is_expired(now)
        ]
        removed = 0
        for session_id in expired:
            if session_id not in self._sessions:
                continue
            await self.delete(session_id)
            removed += 1
        return removed

    async def close_all(self) -> None:
        """Close all sessions during shutdown."""
        for session_id in list(self._sessions):
            await self.delete(session_id, force=True)
        await asyncio.to_thread(shutil.rmtree, self.settings.temp_dir, True)

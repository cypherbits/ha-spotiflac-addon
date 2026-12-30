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

from .config import Settings
from .engine import MornyeEngine
from .errors import SessionCapacityError, SessionNotFoundError
from .metadata import clean_spotify_id
from .models import AudioFormatOut

LOGGER = logging.getLogger(__name__)


@dataclass
class Session:
    """One ready-to-stream audio file owned by the sidecar."""

    session_id: str
    track_id: str
    directory: Path
    file_path: Path
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int
    created_at: float
    expires_at: float
    requests: int = 0

    def is_expired(self, now: float) -> bool:
        """Return whether the session passed its expiry timestamp."""
        return now >= self.expires_at


class SessionManager:
    """Create, serve, expire, and clean up buffered track sessions."""

    def __init__(
        self,
        settings: Settings,
        engine: MornyeEngine,
        *,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self._clock = clock
        self._id_factory = id_factory or (lambda: secrets.token_urlsafe(24))
        self._semaphore = asyncio.Semaphore(settings.max_sessions)
        self._sessions: dict[str, Session] = {}

    @property
    def active_count(self) -> int:
        """Return the number of sessions holding a slot."""
        return len(self._sessions)

    def list_active(self) -> list[Session]:
        """Return snapshots of all active sessions."""
        return list(self._sessions.values())

    async def prepare_storage(self) -> None:
        """Create the temporary root and remove directories from an earlier run."""
        self.settings.temp_dir.mkdir(parents=True, exist_ok=True)
        removed = await asyncio.to_thread(self._remove_orphans_sync)
        if removed:
            LOGGER.info("Removed %d orphaned session directories", removed)

    def _remove_orphans_sync(self) -> int:
        count = 0
        root = self.settings.temp_dir.resolve()
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                count += 1
        return count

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
        session_dir = self.settings.temp_dir / session_id
        try:
            session_dir.mkdir(parents=True, exist_ok=False)
            outcome = await self.engine.download_track(
                f"https://open.spotify.com/track/{cleaned}",
                quality_tier,
                selected_services,
                session_dir,
            )
        except BaseException:
            self._semaphore.release()
            await asyncio.to_thread(shutil.rmtree, session_dir, True)
            raise
        now = self._clock()
        session = Session(
            session_id=session_id,
            track_id=cleaned,
            directory=session_dir,
            file_path=outcome.file_path,
            provider=outcome.provider,
            audio_format=outcome.audio_format,
            duration_ms=outcome.duration_ms,
            size_bytes=outcome.size_bytes,
            created_at=now,
            expires_at=now + self.settings.session_ttl_seconds,
        )
        self._sessions[session_id] = session
        LOGGER.info(
            "Session %s ready: track=%s provider=%s codec=%s duration_ms=%d size=%d",
            session_id,
            cleaned,
            session.provider,
            session.audio_format.codec,
            session.duration_ms,
            session.size_bytes,
        )
        return session

    async def _acquire_slot(self) -> None:
        timeout = self.settings.max_wait_seconds
        if timeout == 0:
            if self._semaphore.locked():
                raise SessionCapacityError("All playback sessions are busy")
            await self._semaphore.acquire()
            return
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=timeout)
        except TimeoutError as exc:
            raise SessionCapacityError(
                "All playback sessions stayed busy past the wait timeout"
            ) from exc

    async def get(self, session_id: str) -> Session:
        """Return an active session or raise when it is missing or expired."""
        session = self._sessions.get(session_id)
        if session is None:
            raise SessionNotFoundError("Playback session not found")
        if session.is_expired(self._clock()):
            await self.delete(session_id)
            raise SessionNotFoundError("Playback session has expired")
        return session

    async def delete(self, session_id: str) -> None:
        """Close a session, release its slot, and remove its temporary files."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            raise SessionNotFoundError("Playback session not found")
        self._semaphore.release()
        await asyncio.to_thread(shutil.rmtree, session.directory, True)
        LOGGER.info("Session %s closed", session_id)

    async def cleanup_expired(self) -> int:
        """Close every session whose expiry has passed."""
        now = self._clock()
        expired = [
            session_id
            for session_id, session in self._sessions.items()
            if session.is_expired(now)
        ]
        for session_id in expired:
            await self.delete(session_id)
        return len(expired)

    async def close_all(self) -> None:
        """Close all sessions during shutdown."""
        for session_id in list(self._sessions):
            await self.delete(session_id)
        await asyncio.to_thread(shutil.rmtree, self.settings.temp_dir, True)

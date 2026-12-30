"""Playback session lifecycle and temporary audio storage."""

from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from .archive import ArchiveStore
from .cache import TrackCache
from .config import Settings
from .engine import (
    DownloadOutcome,
    MornyeEngine,
    find_partial_flac_file,
)
from .errors import (
    DownloadFailedError,
    SessionBusyError,
    SessionCapacityError,
    SessionNotFoundError,
    SpotiflacdError,
)
from .metadata import MetadataService, clean_spotify_id
from .models import AudioFormatOut, TrackOut
from .storage import StoredEntry

LOGGER = logging.getLogger(__name__)

_WAIT_POLL_SECONDS = 0.1
_PROGRESSIVE_POLL_SECONDS = 0.02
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
    progressive: bool = False
    complete: bool = True
    finished: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    download_done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    download_task: asyncio.Task[DownloadOutcome] | None = field(
        default=None, repr=False
    )
    metadata_task: asyncio.Task[TrackOut | None] | None = field(
        default=None, repr=False
    )
    error_code: str | None = None
    error_status: int = 502
    error_message: str = ""

    def __post_init__(self) -> None:
        if self.complete:
            self.finished.set()
            self.download_done.set()

    def is_expired(self, now: float) -> bool:
        """Return whether an idle session passed its expiry timestamp."""
        if not self.finished.is_set():
            return False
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
        """Return a ready session, streaming progressively when enabled."""
        cleaned = clean_spotify_id(track_id, "track")
        quality_tier = self.settings.quality_for(quality)
        selected_services = tuple(services) if services else self.settings.services
        await self.cleanup_expired()
        await self._acquire_slot()
        session_id = self._id_factory()
        session_dir: Path | None = None
        metadata_task: asyncio.Task[TrackOut | None] | None = None
        download_task: asyncio.Task[DownloadOutcome] | None = None
        lock = self._key_lock(f"{cleaned}:{quality_tier}")
        await lock.acquire()
        lock_transferred = False
        try:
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
            track_url = f"https://open.spotify.com/track/{cleaned}"
            if self.settings.progressive_streaming:
                download_task = asyncio.create_task(
                    self.engine.download_track(
                        track_url,
                        quality_tier,
                        selected_services,
                        session_dir,
                    )
                )
                partial = await self._wait_for_partial(session_dir, download_task)
                if partial is not None:
                    partial_path, audio_format, duration_ms = partial
                    if self.archive is not None:
                        metadata_task = asyncio.create_task(
                            self._archive_track_info(cleaned)
                        )
                    now = self._clock()
                    session = Session(
                        session_id=session_id,
                        track_id=cleaned,
                        directory=session_dir,
                        file_path=partial_path,
                        provider="unknown",
                        audio_format=audio_format,
                        duration_ms=duration_ms,
                        size_bytes=0,
                        created_at=now,
                        expires_at=now + self.settings.session_ttl_seconds,
                        progressive=True,
                        complete=False,
                    )
                    coordinator = asyncio.create_task(
                        self._finish_progressive(
                            session,
                            download_task,
                            metadata_task,
                            quality_tier,
                            session_dir,
                            lock,
                        )
                    )
                    session.task = coordinator
                    session.download_task = download_task
                    session.metadata_task = metadata_task
                    self._sessions[session_id] = session
                    lock_transferred = True
                    LOGGER.info(
                        "Session %s streaming progressively: track=%s codec=%s "
                        "duration_ms=%d",
                        session_id,
                        cleaned,
                        audio_format.codec,
                        duration_ms,
                    )
                    return session
                outcome = await download_task
            else:
                outcome = await self.engine.download_track(
                    track_url,
                    quality_tier,
                    selected_services,
                    session_dir,
                )
            entry, session_directory = await self._persist_outcome(
                cleaned, quality_tier, outcome, session_dir
            )
            now = self._clock()
            session = self._make_session(
                session_id,
                cleaned,
                entry,
                directory=session_directory,
                cached=False,
                created_at=now,
            )
        except BaseException:
            if metadata_task is not None and not metadata_task.done():
                metadata_task.cancel()
                with suppress(asyncio.CancelledError):
                    await metadata_task
            if download_task is not None and not download_task.done():
                download_task.cancel()
                with suppress(asyncio.CancelledError):
                    await download_task
            self._semaphore.release()
            if session_dir is not None:
                await asyncio.to_thread(shutil.rmtree, session_dir, True)
            raise
        finally:
            if not lock_transferred:
                lock.release()
        self._sessions[session_id] = session
        self._log_ready(session)
        return session

    async def _persist_outcome(
        self,
        track_id: str,
        quality: str,
        outcome: DownloadOutcome,
        session_dir: Path,
        *,
        metadata_task: asyncio.Task[TrackOut | None] | None = None,
    ) -> tuple[StoredEntry, Path | None]:
        entry = StoredEntry(
            file_path=outcome.file_path,
            provider=outcome.provider,
            audio_format=outcome.audio_format,
            duration_ms=outcome.duration_ms,
            size_bytes=outcome.size_bytes,
        )
        session_directory: Path | None = session_dir
        if self.cache is not None and _is_lossless(outcome.audio_format):
            try:
                stored = await asyncio.to_thread(
                    self.cache.put,
                    track_id,
                    quality,
                    outcome.file_path,
                    provider=outcome.provider,
                    audio_format=outcome.audio_format,
                    duration_ms=outcome.duration_ms,
                    size_bytes=outcome.size_bytes,
                )
            except Exception as exc:  # noqa: BLE001 - cache must not break playback
                LOGGER.warning("Could not store completed track in cache: %s", exc)
            else:
                entry = stored
                session_directory = None
                await asyncio.to_thread(shutil.rmtree, session_dir, True)
        elif self.archive is not None and _is_lossless(outcome.audio_format):
            try:
                track_info = (
                    await metadata_task
                    if metadata_task is not None
                    else await self._archive_track_info(track_id)
                )
                stored = await asyncio.to_thread(
                    self.archive.put,
                    track_id,
                    quality,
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
                entry = stored
                session_directory = None
                await asyncio.to_thread(shutil.rmtree, session_dir, True)
        elif self.archive is not None or self.cache is not None:
            LOGGER.info(
                "Not persisting track %s: codec %s is not lossless",
                track_id,
                outcome.audio_format.codec,
            )
        return entry, session_directory

    async def _wait_for_partial(
        self,
        session_dir: Path,
        download_task: asyncio.Task[DownloadOutcome],
    ) -> tuple[Path, AudioFormatOut, int] | None:
        while not download_task.done():
            partial = find_partial_flac_file(session_dir)
            if partial is not None:
                try:
                    audio_format, duration_ms = await self.engine.probe_prefix(partial)
                except Exception:  # noqa: BLE001 - more bytes may make it probeable
                    pass
                else:
                    if (
                        not download_task.done()
                        and partial.exists()
                        and audio_format.codec.lower() == "flac"
                        and duration_ms > 0
                    ):
                        return partial, audio_format, duration_ms
            if download_task.done():
                break
            await asyncio.wait(
                {download_task}, timeout=_PROGRESSIVE_POLL_SECONDS
            )
        return None

    async def _finish_progressive(
        self,
        session: Session,
        download_task: asyncio.Task[DownloadOutcome],
        metadata_task: asyncio.Task[TrackOut | None] | None,
        quality: str,
        session_dir: Path,
        lock: asyncio.Lock,
    ) -> None:
        try:
            outcome = await download_task
            session.download_done.set()
            entry, session_directory = await self._persist_outcome(
                session.track_id,
                quality,
                outcome,
                session_dir,
                metadata_task=metadata_task,
            )
            now = self._clock()
            session.file_path = entry.file_path
            session.directory = session_directory
            session.provider = entry.provider
            session.audio_format = entry.audio_format
            session.duration_ms = entry.duration_ms
            session.size_bytes = entry.size_bytes
            session.complete = True
            session.expires_at = max(
                session.expires_at, now + self.settings.session_ttl_seconds
            )
            LOGGER.info(
                "Session %s completed after progressive stream: track=%s "
                "provider=%s codec=%s duration_ms=%d size=%d",
                session.session_id,
                session.track_id,
                session.provider,
                session.audio_format.codec,
                session.duration_ms,
                session.size_bytes,
            )
        except asyncio.CancelledError:
            session.error_code = DownloadFailedError.code
            session.error_status = DownloadFailedError.status_code
            session.error_message = "Download cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - report failure on open HTTP streams
            if isinstance(exc, SpotiflacdError):
                session.error_code = exc.code
                session.error_status = exc.status_code
                session.error_message = exc.message
            else:
                session.error_code = DownloadFailedError.code
                session.error_status = DownloadFailedError.status_code
                session.error_message = str(exc).strip() or type(exc).__name__
            LOGGER.warning(
                "Progressive download failed for track %s: %s",
                session.track_id,
                session.error_message,
            )
        finally:
            session.download_done.set()
            if download_task is not None and not download_task.done():
                download_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await download_task
            if metadata_task is not None:
                if not metadata_task.done():
                    metadata_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await metadata_task
            session.finished.set()
            lock.release()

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
        created_at: float | None = None,
    ) -> Session:
        now = self._clock() if created_at is None else created_at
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
        if session.task is not None and not session.task.done():
            if session.download_task is not None and not session.download_task.done():
                session.download_task.cancel()
            if session.metadata_task is not None and not session.metadata_task.done():
                session.metadata_task.cancel()
            with suppress(asyncio.CancelledError):
                await session.task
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

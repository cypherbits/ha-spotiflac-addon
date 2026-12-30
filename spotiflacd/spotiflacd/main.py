"""FastAPI application for the SpotiFLAC playback sidecar."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import __version__
from .browser import ensure_solver_webgl
from .config import Settings
from .engine import MornyeEngine
from .errors import (
    InvalidRangeError,
    SessionCapacityError,
    SessionNotFoundError,
    SpotiflacdError,
    UnauthorizedError,
)
from .metadata import MetadataService, probe_metadata_ready
from .models import (
    AlbumOut,
    ArtistOut,
    ErrorOut,
    InfoOut,
    SearchResultsOut,
    SessionOut,
    StreamCreatedOut,
    StreamCreateRequest,
    TrackOut,
)
from .sessions import Session, SessionManager

LOGGER = logging.getLogger("spotiflacd")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_PROGRESSIVE_RANGE_RE = re.compile(r"^bytes=0-(?:\d+)?$")
_CHUNK_SIZE = 64 * 1024
_PROGRESSIVE_POLL_SECONDS = 0.02

_MEDIA_TYPES = {
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "wav": "audio/wav",
    "wma": "audio/x-ms-wma",
}


class _Services:
    """Container for the objects shared across requests."""

    def __init__(
        self,
        settings: Settings,
        engine: MornyeEngine,
        metadata: MetadataService,
        sessions: SessionManager,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.metadata = metadata
        self.sessions = sessions


def _configure_sidecar_logging() -> None:
    """Show concise sidecar lifecycle logs at INFO regardless of Mornye verbosity."""
    logger = logging.getLogger("spotiflacd")
    logger.setLevel(logging.INFO)
    if not any(getattr(handler, "_spotiflacd_handler", False) for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
        setattr(handler, "_spotiflacd_handler", True)
        logger.addHandler(handler)
    logger.propagate = False


def _services(request: Request) -> _Services:
    return request.app.state.services


async def _require_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    token = _services(request).settings.token
    expected = f"Bearer {token}"
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise UnauthorizedError("Missing or invalid bearer token")


async def _cleanup_loop(manager: SessionManager, interval: int) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await manager.cleanup_expired()
            await manager.cleanup_cache()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - cleanup must never stop the loop
            LOGGER.exception("Playback session or cache cleanup failed")


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    payload = ErrorOut(error={"code": code, "message": message}).model_dump()
    return JSONResponse(status_code=status_code, content=payload)


def create_app(
    settings: Settings | None = None,
    *,
    engine: MornyeEngine | None = None,
    metadata: MetadataService | None = None,
) -> FastAPI:
    """Build the sidecar application; uvicorn loads this as a factory."""
    _configure_sidecar_logging()
    resolved_settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_engine = engine or MornyeEngine(resolved_settings)
        resolved_metadata = metadata or MetadataService()
        sessions = SessionManager(
            resolved_settings, resolved_engine, metadata=resolved_metadata
        )
        app.state.services = _Services(
            resolved_settings, resolved_engine, resolved_metadata, sessions
        )
        await sessions.prepare_storage()
        if settings is None:
            await resolved_engine.sync_extensions()
            await asyncio.to_thread(ensure_solver_webgl)
        cleanup_task = asyncio.create_task(
            _cleanup_loop(sessions, resolved_settings.cleanup_interval_seconds)
        )
        try:
            yield
        finally:
            cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup_task
            await sessions.close_all()

    app = FastAPI(
        title="spotiflacd",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.exception_handler(SpotiflacdError)
    async def handle_domain_error(
        _request: Request, exc: SpotiflacdError
    ) -> JSONResponse:
        headers = {"Retry-After": "5"} if isinstance(exc, SessionCapacityError) else None
        payload = ErrorOut(error={"code": exc.code, "message": exc.message}).model_dump()
        return JSONResponse(
            status_code=exc.status_code, content=payload, headers=headers
        )

    @app.exception_handler(InvalidRangeError)
    async def handle_range_error(
        _request: Request, exc: InvalidRangeError
    ) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
        message = first.get("msg", "Invalid request")
        if location:
            message = f"{location}: {message}"
        return _error_response(422, "invalid_request", message)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        LOGGER.exception("Unhandled sidecar error", exc_info=exc)
        return _error_response(500, "internal_error", "Internal sidecar error")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Liveness probe that never touches the network."""
        return {"status": "ok", "service": "spotiflacd", "version": __version__}

    @app.get("/v1/info", response_model=InfoOut, dependencies=[Depends(_require_auth)])
    async def info(request: Request) -> InfoOut:
        """Return versions and installed extension capabilities."""
        services = _services(request)
        providers = await services.engine.list_providers()
        return InfoOut(
            version=__version__,
            mornye_version=services.engine.mornye_version,
            providers=providers,
            metadata_ready=await probe_metadata_ready(),
            default_quality=services.settings.lossless_quality,
            hi_res_quality=services.settings.hi_res_quality,
            max_sessions=services.settings.max_sessions,
            session_ttl_seconds=services.settings.session_ttl_seconds,
            storage_mode=services.settings.storage_mode,
            progressive_streaming=services.settings.progressive_streaming,
        )

    @app.get(
        "/v1/search", response_model=SearchResultsOut, dependencies=[Depends(_require_auth)]
    )
    async def search(
        request: Request,
        q: str = Query(min_length=1, max_length=200),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> SearchResultsOut:
        """Search tracks, albums, and artists in the metadata catalog."""
        return await _services(request).metadata.search(q, limit)

    @app.get(
        "/v1/tracks/{track_id}", response_model=TrackOut, dependencies=[Depends(_require_auth)]
    )
    async def get_track(track_id: str, request: Request) -> TrackOut:
        """Return one track by Spotify id, URI, or URL."""
        return await _services(request).metadata.track(track_id)

    @app.get(
        "/v1/albums/{album_id}", response_model=AlbumOut, dependencies=[Depends(_require_auth)]
    )
    async def get_album(album_id: str, request: Request) -> AlbumOut:
        """Return an album and its tracks."""
        return await _services(request).metadata.album(album_id)

    @app.get(
        "/v1/artists/{artist_id}", response_model=ArtistOut, dependencies=[Depends(_require_auth)]
    )
    async def get_artist(artist_id: str, request: Request) -> ArtistOut:
        """Return an artist profile."""
        return await _services(request).metadata.artist(artist_id)

    @app.get(
        "/v1/artists/{artist_id}/albums",
        response_model=list[AlbumOut],
        dependencies=[Depends(_require_auth)],
    )
    async def get_artist_albums(
        artist_id: str,
        request: Request,
        limit: int = Query(default=100, ge=1, le=200),
    ) -> list[AlbumOut]:
        """Return albums attributed to an artist."""
        return await _services(request).metadata.artist_albums(artist_id, limit)

    @app.post(
        "/v1/streams", response_model=StreamCreatedOut, dependencies=[Depends(_require_auth)]
    )
    async def create_stream(
        payload: StreamCreateRequest, request: Request
    ) -> StreamCreatedOut:
        """Download one track into a private session and return its stream URL."""
        services = _services(request)
        session = await services.sessions.create(
            payload.track_id, payload.quality, payload.services
        )
        base_url = services.settings.public_url or str(request.base_url).rstrip("/")
        return StreamCreatedOut(
            session_id=session.session_id,
            url=f"{base_url}/v1/streams/{session.session_id}",
            provider=session.provider,
            audio_format=session.audio_format,
            duration_ms=session.duration_ms,
            size_bytes=session.size_bytes,
            expires_at=session.expires_at,
        )

    @app.get("/v1/sessions", response_model=list[SessionOut], dependencies=[Depends(_require_auth)])
    async def list_sessions(request: Request) -> list[SessionOut]:
        """List active playback sessions without exposing filesystem paths."""
        return [
            SessionOut(
                session_id=item.session_id,
                track_id=item.track_id,
                provider=item.provider,
                mode="buffered",
                size_bytes=item.size_bytes,
                created_at=item.created_at,
                expires_at=item.expires_at,
                requests=item.requests,
                active_streams=item.active_streams,
            )
            for item in _services(request).sessions.list_active()
        ]

    @app.delete(
        "/v1/sessions/{session_id}", status_code=204, dependencies=[Depends(_require_auth)]
    )
    async def delete_session(
        session_id: str,
        request: Request,
        force: bool = Query(default=False),
    ) -> Response:
        """Close a playback session and delete its temporary audio."""
        await _services(request).sessions.delete(session_id, force=force)
        return Response(status_code=204)

    @app.get("/v1/streams/{session_id}")
    async def stream_audio(session_id: str, request: Request) -> Response:
        """Serve a session file with single-range byte support."""
        return await _serve_session(request, session_id, head=False)

    @app.head("/v1/streams/{session_id}")
    async def head_stream(session_id: str, request: Request) -> Response:
        """Return headers for a session file without a body."""
        return await _serve_session(request, session_id, head=True)

    return app


def _parse_range(header: str, size: int) -> tuple[int, int]:
    """Return an inclusive (start, end) byte range or raise InvalidRangeError."""
    if size <= 0:
        raise InvalidRangeError("The session file is empty")
    match = _RANGE_RE.fullmatch(header.strip())
    if not match:
        raise InvalidRangeError("Only a single bytes range is supported")
    start_text, end_text = match.groups()
    if not start_text and not end_text:
        raise InvalidRangeError("Range has no bounds")
    if not start_text:
        suffix = int(end_text)
        if suffix <= 0:
            raise InvalidRangeError("Suffix range must be positive")
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    if start >= size or end < start:
        raise InvalidRangeError("Range starts beyond the end of the file")
    return start, min(end, size - 1)


def _open_file(path: Any, start: int) -> Any:
    handle = path.open("rb")
    handle.seek(start)
    return handle


async def _iter_file(path: Any, start: int, length: int) -> AsyncIterator[bytes]:
    handle = await asyncio.to_thread(_open_file, path, start)
    try:
        remaining = length
        while remaining > 0:
            chunk = await asyncio.to_thread(
                handle.read, min(_CHUNK_SIZE, remaining)
            )
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        await asyncio.to_thread(handle.close)


def _allows_progressive_stream(range_header: str | None) -> bool:
    return range_header is None or bool(
        _PROGRESSIVE_RANGE_RE.fullmatch(range_header.strip())
    )


async def _serve_progressive(
    request: Request,
    session: Session,
    sessions: SessionManager,
) -> Response | None:
    if session.finished.is_set():
        return None
    try:
        handle = await asyncio.to_thread(_open_file, session.file_path, 0)
    except OSError:
        return None
    if session.finished.is_set():
        await asyncio.to_thread(handle.close)
        return None
    media_type = _MEDIA_TYPES.get(session.audio_format.content_type) or (
        mimetypes.guess_type(session.file_path.name)[0] or "application/octet-stream"
    )
    headers = {
        "Accept-Ranges": "none",
        "Cache-Control": "no-store",
        "Content-Disposition": (
            f'inline; filename="track.{session.audio_format.content_type}"'
        ),
        "X-Content-Type-Options": "nosniff",
    }
    sessions.touch(session)
    session.requests += 1
    sessions.begin_stream(session)

    async def stream_body() -> AsyncIterator[bytes]:
        try:
            async for chunk in _iter_progressive(handle, session):
                yield chunk
        finally:
            sessions.end_stream(session)

    return StreamingResponse(
        stream_body(),
        status_code=200,
        headers=headers,
        media_type=media_type,
    )


async def _iter_progressive(handle: Any, session: Session) -> AsyncIterator[bytes]:
    try:
        while True:
            chunk = await asyncio.to_thread(handle.read, _CHUNK_SIZE)
            if chunk:
                yield chunk
                continue
            if session.download_done.is_set():
                tail = await asyncio.to_thread(handle.read, _CHUNK_SIZE)
                if tail:
                    yield tail
                    continue
                break
            try:
                await asyncio.wait_for(
                    session.download_done.wait(),
                    timeout=_PROGRESSIVE_POLL_SECONDS,
                )
            except TimeoutError:
                pass
    finally:
        await asyncio.to_thread(handle.close)


async def _serve_session(request: Request, session_id: str, *, head: bool) -> Response:
    sessions = _services(request).sessions
    try:
        session: Session = await sessions.get(session_id)
    except SessionNotFoundError as exc:
        return _error_response(exc.status_code, exc.code, exc.message)
    if session.error_code:
        return _error_response(
            session.error_status, session.error_code, session.error_message
        )
    range_header = request.headers.get("range")
    if session.progressive and not session.finished.is_set():
        if not head and _allows_progressive_stream(range_header):
            progressive = await _serve_progressive(request, session, sessions)
            if progressive is not None:
                return progressive
        await session.finished.wait()
        try:
            session = await sessions.get(session_id)
        except SessionNotFoundError as exc:
            return _error_response(exc.status_code, exc.code, exc.message)
        if session.error_code:
            return _error_response(
                session.error_status, session.error_code, session.error_message
            )
    size = session.size_bytes
    status_code = 200
    start = 0
    end = size - 1
    if range_header:
        try:
            start, end = _parse_range(range_header, size)
        except InvalidRangeError as exc:
            response = _error_response(exc.status_code, exc.code, exc.message)
            response.headers["Content-Range"] = f"bytes */{size}"
            response.headers["Accept-Ranges"] = "bytes"
            return response
        status_code = 206
    length = end - start + 1
    media_type = _MEDIA_TYPES.get(session.audio_format.content_type) or (
        mimetypes.guess_type(session.file_path.name)[0] or "application/octet-stream"
    )
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Cache-Control": "no-store",
        "Content-Disposition": f'inline; filename="track.{session.audio_format.content_type}"',
        "X-Content-Type-Options": "nosniff",
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    sessions.touch(session)
    session.requests += 1
    if head:
        return Response(status_code=status_code, headers=headers, media_type=media_type)
    sessions.begin_stream(session)

    async def stream_body() -> AsyncIterator[bytes]:
        try:
            async for chunk in _iter_file(session.file_path, start, length):
                yield chunk
        finally:
            sessions.end_stream(session)

    return StreamingResponse(
        stream_body(),
        status_code=status_code,
        headers=headers,
        media_type=media_type,
    )

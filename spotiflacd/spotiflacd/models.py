"""Wire models shared by spotiflacd endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

QualityHint = Literal["lossless", "hi_res"]


class AudioFormatOut(BaseModel):
    """Normalized description of the audio inside a playback session."""

    content_type: str
    codec: str
    container: str
    sample_rate: int | None = None
    bit_depth: int | None = None
    channels: int | None = None
    bit_rate: int | None = None


class TrackOut(BaseModel):
    """A track returned by search or lookup endpoints."""

    id: str
    title: str
    artists: str = ""
    artist_names: list[str] = Field(default_factory=list)
    artist_id: str = ""
    album: str = ""
    album_id: str = ""
    isrc: str = ""
    duration_ms: int = 0
    track_number: int = 0
    disc_number: int = 1
    release_date: str = ""
    cover_url: str = ""
    external_url: str = ""
    explicit: bool = False


class AlbumOut(BaseModel):
    """An album and, when requested, its track listing."""

    id: str
    name: str
    artists: str = ""
    artist_names: list[str] = Field(default_factory=list)
    artist_id: str = ""
    release_date: str = ""
    cover_url: str = ""
    external_url: str = ""
    tracks: list[TrackOut] = Field(default_factory=list)


class ArtistOut(BaseModel):
    """An artist profile."""

    id: str
    name: str
    biography: str = ""
    cover_url: str = ""
    external_url: str = ""


class SearchResultsOut(BaseModel):
    """Results grouped by media type."""

    tracks: list[TrackOut] = Field(default_factory=list)
    albums: list[AlbumOut] = Field(default_factory=list)
    artists: list[ArtistOut] = Field(default_factory=list)


class StreamCreateRequest(BaseModel):
    """Request to prepare a playable audio session for a track."""

    model_config = ConfigDict(extra="forbid")

    track_id: str = Field(min_length=1, max_length=200)
    quality: QualityHint | None = None
    services: list[str] | None = None


class StreamCreatedOut(BaseModel):
    """Response returned once the playback session is ready."""

    session_id: str
    url: str
    mode: Literal["buffered"] = "buffered"
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int
    expires_at: float


class SessionOut(BaseModel):
    """Sanitized diagnostics for an active playback session."""

    session_id: str
    track_id: str
    provider: str
    mode: str
    size_bytes: int
    created_at: float
    expires_at: float
    requests: int
    active_streams: int = 0


class InfoOut(BaseModel):
    """Service information used by the Music Assistant provider."""

    service: str = "spotiflacd"
    version: str
    mornye_version: str | None
    providers: list[dict[str, Any]]
    metadata_ready: bool
    default_quality: str
    hi_res_quality: str
    max_sessions: int
    session_ttl_seconds: int
    storage_mode: str = "cache"
    progressive_streaming: bool = False


class ErrorBody(BaseModel):
    """Error envelope for API failures."""

    code: str
    message: str


class ErrorOut(BaseModel):
    """Top-level error response."""

    error: ErrorBody

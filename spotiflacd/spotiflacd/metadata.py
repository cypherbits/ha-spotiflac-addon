"""Catalog metadata facade built on Mornye's Spotify metadata provider."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from .errors import InvalidRequestError, MetadataUnavailableError, TrackNotFoundError
from .models import AlbumOut, ArtistOut, SearchResultsOut, TrackOut

LOGGER = logging.getLogger(__name__)

_SPOTIFY_URL_RE = re.compile(
    r"(?:spotify:(?P<uri_kind>track|album|artist):|open\.spotify\.com/(?P<url_kind>track|album|artist)/)"
    r"(?P<id>[A-Za-z0-9_-]{1,80})",
    re.IGNORECASE,
)
_RAW_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def clean_spotify_id(value: str, kind: str) -> str:
    """Return the raw Spotify id from a raw id, URI, or open.spotify.com URL."""
    raw = (value or "").strip()
    match = _SPOTIFY_URL_RE.search(raw)
    if match:
        found_kind = (match.group("uri_kind") or match.group("url_kind")).lower()
        if found_kind != kind:
            raise InvalidRequestError(f"Expected a Spotify {kind} id, got {found_kind}")
        return match.group("id")
    if _RAW_ID_RE.fullmatch(raw):
        return raw
    raise InvalidRequestError(f"Invalid Spotify {kind} identifier")


def _metadata_client() -> Any:
    """Instantiate Mornye's Spotify metadata client from the utilities extension."""
    try:
        from mornye.core.spotify_metadata import SpotifyMetadataClient

        return SpotifyMetadataClient()
    except Exception as exc:  # noqa: BLE001 - Mornye raises plain RuntimeError here
        raise MetadataUnavailableError(
            "Mornye metadata support is unavailable; install the utilities extension "
            "from the configured registry and restart the sidecar"
        ) from exc


def _normalize_artist_names(value: Any) -> list[str]:
    """Return a clean list of artist names from a raw metadata value."""
    if not isinstance(value, list):
        return []
    return [
        item.strip()
        for item in value
        if isinstance(item, str) and item.strip()
    ]


def _track_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    return {
        key: getattr(raw, key)
        for key in (
            "id",
            "title",
            "artists",
            "artist_names",
            "album",
            "album_id",
            "artist_id",
            "isrc",
            "duration_ms",
            "track_number",
            "disc_number",
            "release_date",
            "cover_url",
            "external_url",
            "is_explicit",
        )
        if hasattr(raw, key)
    }


def track_from_raw(raw: Any) -> TrackOut:
    """Convert a Mornye TrackMetadata object or mapping into TrackOut."""
    data = _track_dict(raw)
    if not data.get("id"):
        raise TrackNotFoundError("Track has no identifier")
    return TrackOut(
        id=str(data.get("id") or ""),
        title=str(data.get("title") or data.get("name") or "Unknown title"),
        artists=str(data.get("artists") or ""),
        artist_names=_normalize_artist_names(data.get("artist_names")),
        artist_id=str(data.get("artist_id") or ""),
        album=str(data.get("album") or data.get("album_name") or ""),
        album_id=str(data.get("album_id") or ""),
        isrc=str(data.get("isrc") or ""),
        duration_ms=int(data.get("duration_ms") or 0),
        track_number=int(data.get("track_number") or 0),
        disc_number=int(data.get("disc_number") or 1),
        release_date=str(data.get("release_date") or ""),
        cover_url=str(data.get("cover_url") or data.get("images") or ""),
        external_url=str(
            data.get("external_url") or data.get("external_urls") or ""
        ),
        explicit=bool(data.get("is_explicit", data.get("explicit", False))),
    )


def album_from_search(raw: dict[str, Any]) -> AlbumOut:
    """Convert one album entry from Mornye search results."""
    return AlbumOut(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or raw.get("title") or "Unknown album"),
        artists=str(raw.get("artists") or raw.get("artist") or ""),
        artist_names=_normalize_artist_names(raw.get("artist_names")),
        release_date=str(raw.get("release_date") or ""),
        cover_url=str(raw.get("cover_url") or raw.get("images") or ""),
        external_url=str(
            raw.get("external_url") or raw.get("external_urls") or ""
        ),
    )


def artist_from_search(raw: dict[str, Any]) -> ArtistOut:
    """Convert one artist entry from Mornye search results."""
    return ArtistOut(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or raw.get("title") or "Unknown artist"),
        cover_url=str(raw.get("cover_url") or raw.get("images") or ""),
        external_url=str(
            raw.get("external_url") or raw.get("external_urls") or ""
        ),
    )


class MetadataService:
    """Async metadata operations exposed by the sidecar HTTP API."""

    def __init__(self, client_factory: Any = None) -> None:
        self._client_factory = client_factory or _metadata_client

    def _client(self) -> Any:
        try:
            return self._client_factory()
        except MetadataUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MetadataUnavailableError(str(exc)) from exc

    @staticmethod
    def _raise_not_found(exc: Exception, what: str) -> None:
        text = str(exc).lower()
        if isinstance(exc, (KeyError, LookupError, ValueError)) or any(
            marker in text
            for marker in ("not found", "not available", "404", "does not exist", "invalid")
        ):
            raise TrackNotFoundError(f"{what} not found") from exc
        raise MetadataUnavailableError(f"Metadata lookup failed: {exc}") from exc

    async def search(self, query: str, limit: int = 20) -> SearchResultsOut:
        """Search the catalog and normalize the returned tracks, albums, and artists."""
        query = query.strip()
        if not query:
            raise InvalidRequestError("Search query must not be empty")
        client = self._client()
        try:
            raw = await client.search_async(query, limit=limit)
        except Exception as exc:  # noqa: BLE001 - translated at the boundary
            LOGGER.warning("Mornye search failed: %s", exc)
            raise MetadataUnavailableError(f"Search failed: {exc}") from exc
        tracks = [track_from_raw(item) for item in (raw.get("tracks") or [])[:limit]]
        albums = [
            album_from_search(item)
            for item in (raw.get("albums") or [])
            if isinstance(item, dict) and item.get("id")
        ][:limit]
        artists = [
            artist_from_search(item)
            for item in (raw.get("artists") or [])
            if isinstance(item, dict) and item.get("id")
        ][:limit]
        return SearchResultsOut(
            tracks=[track for track in tracks if track.id],
            albums=albums,
            artists=artists,
        )

    async def track(self, track_id: str) -> TrackOut:
        """Return a single track by Spotify id, URI, or URL."""
        cleaned = clean_spotify_id(track_id, "track")
        client = self._client()
        try:
            raw = await client.get_track_async(cleaned)
        except Exception as exc:  # noqa: BLE001
            self._raise_not_found(exc, "Track")
            raise AssertionError("unreachable") from None  # pragma: no cover
        if raw is None:
            raise TrackNotFoundError("Track not found")
        return track_from_raw(raw)

    async def album(self, album_id: str) -> AlbumOut:
        """Return an album and all of its tracks."""
        cleaned = clean_spotify_id(album_id, "album")
        client = self._client()
        try:
            info, raw_tracks = await client.get_album_tracks_async(cleaned)
        except Exception as exc:  # noqa: BLE001
            self._raise_not_found(exc, "Album")
            raise AssertionError("unreachable") from None  # pragma: no cover
        tracks = [track_from_raw(item) for item in raw_tracks]
        artists = next((track.artists for track in tracks if track.artists), "")
        artist_names = next(
            (track.artist_names for track in tracks if track.artist_names), []
        )
        if not artist_names:
            artist_names = _normalize_artist_names((info or {}).get("artist_names"))
        artist_id = next((track.artist_id for track in tracks if track.artist_id), "")
        return AlbumOut(
            id=cleaned,
            name=str((info or {}).get("name") or "Unknown album"),
            artists=str((info or {}).get("artists") or artists),
            artist_names=artist_names,
            artist_id=str((info or {}).get("artist_id") or artist_id),
            release_date=str((info or {}).get("release_date") or ""),
            cover_url=str((info or {}).get("cover_url") or ""),
            external_url=f"https://open.spotify.com/album/{cleaned}",
            tracks=tracks,
        )

    async def artist(self, artist_id: str) -> ArtistOut:
        """Return an artist profile."""
        cleaned = clean_spotify_id(artist_id, "artist")
        client = self._client()
        try:
            raw = await client.get_artist_profile_async(cleaned)
        except Exception as exc:  # noqa: BLE001
            self._raise_not_found(exc, "Artist")
            raise AssertionError("unreachable") from None  # pragma: no cover
        profile = (raw or {}).get("profile") or {}
        name = str(profile.get("name") or "")
        if not name:
            raise TrackNotFoundError("Artist not found")
        return ArtistOut(
            id=cleaned,
            name=name,
            biography=str(profile.get("biography") or ""),
            cover_url=str((raw or {}).get("avatar") or ""),
            external_url=f"https://open.spotify.com/artist/{cleaned}",
        )

    async def artist_albums(self, artist_id: str, limit: int = 100) -> list[AlbumOut]:
        """Return an artist's albums, built from the tracks Mornye resolves."""
        cleaned = clean_spotify_id(artist_id, "artist")
        client = self._client()
        try:
            _info, raw_tracks = await client.get_artist_albums_async(cleaned)
        except Exception as exc:  # noqa: BLE001
            self._raise_not_found(exc, "Artist")
            raise AssertionError("unreachable") from None  # pragma: no cover
        albums: dict[str, AlbumOut] = {}
        for raw in raw_tracks:
            track = track_from_raw(raw)
            if not track.album_id or track.album_id in albums:
                continue
            albums[track.album_id] = AlbumOut(
                id=track.album_id,
                name=track.album or "Unknown album",
                artists=track.artists,
                artist_names=list(track.artist_names),
                artist_id=track.artist_id or cleaned,
                release_date=track.release_date,
                cover_url=track.cover_url,
                external_url=f"https://open.spotify.com/album/{track.album_id}",
            )
        ordered = sorted(albums.values(), key=lambda item: item.release_date, reverse=True)
        return ordered[:limit]


async def probe_metadata_ready() -> bool:
    """Return whether the utilities extension can serve metadata requests."""
    try:
        await asyncio.to_thread(_metadata_client)
    except Exception:  # noqa: BLE001
        return False
    return True

"""Deterministic Spotify metadata client for integration tests."""

from __future__ import annotations

import re

from mornye.core.models import TrackMetadata

TRACK_ID = "mocktrack1"
ALBUM_ID = "mockalbum1"
ARTIST_ID = "mockartist1"

TRACK = {
    "id": TRACK_ID,
    "title": "Test Tone",
    "artists": "Mock Artist",
    "album": "Mock Album",
    "album_artist": "Mock Artist",
    "isrc": "TEST00000001",
    "track_number": 1,
    "disc_number": 1,
    "total_tracks": 1,
    "total_discs": 1,
    "duration_ms": 4000,
    "release_date": "2026-01-02",
    "cover_url": "https://example.test/cover.jpg",
    "external_url": "https://open.spotify.com/track/mocktrack1",
    "album_id": ALBUM_ID,
    "album_url": "https://open.spotify.com/album/mockalbum1",
    "artist_id": ARTIST_ID,
    "artist_url": "https://open.spotify.com/artist/mockartist1",
    "artist_names": ["Mock Artist"],
    "album_artist_names": ["Mock Artist"],
    "is_explicit": False,
}

ALBUM = {
    "id": ALBUM_ID,
    "name": "Mock Album",
    "artists": "Mock Artist",
    "cover_url": "https://example.test/album.jpg",
    "release_date": "2026-01-02",
    "external_url": "https://open.spotify.com/album/mockalbum1",
}

ARTIST = {
    "id": ARTIST_ID,
    "name": "Mock Artist",
    "cover_url": "https://example.test/artist.jpg",
    "external_url": "https://open.spotify.com/artist/mockartist1",
}

_SPOTIFY_RE = re.compile(
    r"(?:spotify:(?P<uri_type>track|album|artist):|open\.spotify\.com/(?P<url_type>track|album|artist)/)"
    r"(?P<id>[A-Za-z0-9_-]+)"
)


def parse_spotify_url(uri: str, _resolved: bool = False) -> dict[str, str]:
    """Parse the synthetic Spotify track URL used by the integration tests."""
    match = _SPOTIFY_RE.search(str(uri or ""))
    if not match:
        raise ValueError("Unsupported Spotify URL")
    resource_type = match.group("uri_type") or match.group("url_type")
    return {"type": resource_type, "id": match.group("id")}


class SpotifyMetadataClient:
    """In-memory metadata provider with no network or account dependency."""

    def __init__(self, timeout_s: int = 10) -> None:
        self.timeout_s = timeout_s

    async def search_async(self, query: str, limit: int = 20) -> dict[str, list]:
        haystack = "test tone mock artist mock album mocktrack1"
        if query.strip().lower() not in haystack and not haystack.startswith(query.strip().lower()):
            return {"tracks": [], "albums": [], "artists": [], "playlists": []}
        return {
            "tracks": [self._track()],
            "albums": [dict(ALBUM)],
            "artists": [dict(ARTIST)],
            "playlists": [],
        }

    async def get_track_async(self, track_id: str) -> TrackMetadata:
        if track_id != TRACK_ID:
            raise ValueError("track not found")
        return self._track()

    async def get_album_tracks_async(self, album_id: str) -> tuple[dict, list[TrackMetadata]]:
        if album_id != ALBUM_ID:
            raise ValueError("album not found")
        return (
            {
                "name": ALBUM["name"],
                "cover_url": ALBUM["cover_url"],
                "release_date": ALBUM["release_date"],
            },
            [self._track()],
        )

    async def get_artist_profile_async(self, artist_id: str) -> dict:
        if artist_id != ARTIST_ID:
            raise ValueError("artist not found")
        return {
            "id": ARTIST_ID,
            "profile": {"name": "Mock Artist", "biography": "A synthetic test artist."},
            "avatar": ARTIST["cover_url"],
        }

    async def get_artist_albums_async(
        self, artist_id: str, include_groups: str = "album,single"
    ) -> tuple[dict, list[TrackMetadata]]:
        if artist_id != ARTIST_ID:
            raise ValueError("artist not found")
        return {"id": ARTIST_ID}, [self._track()]

    async def get_track_preview_async(self, track_id: str) -> str:
        return ""

    async def enrich_track_async(self, track: TrackMetadata) -> TrackMetadata:
        return track

    async def get_url_async(
        self, spotify_url: str, include_featuring: bool = True
    ) -> tuple[str, list[TrackMetadata], str, dict]:
        info = parse_spotify_url(spotify_url)
        resource_type = info["type"]
        if resource_type == "track":
            track = await self.get_track_async(info["id"])
            return track.title, [track], "", {}
        if resource_type == "album":
            album, tracks = await self.get_album_tracks_async(info["id"])
            return album.get("name", "Unknown Album"), tracks, album.get("cover_url", ""), {}
        if resource_type == "artist":
            profile, tracks = await self.get_artist_albums_async(info["id"])
            return (
                profile.get("profile", {}).get("name", "Unknown Artist"),
                tracks,
                profile.get("avatar", ""),
                {},
            )
        raise ValueError("playlist not found")

    async def get_metadata_from_url_async(self, url: str) -> TrackMetadata:
        _title, tracks, _cover, _meta = await self.get_url_async(url)
        return tracks[0]

    @staticmethod
    def _track() -> TrackMetadata:
        return TrackMetadata(**TRACK)

"""Unit tests for spotiflacd services and HTTP endpoints."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from mornye.core.models import TrackMetadata

from spotiflacd import __version__
from spotiflacd.config import Settings
from spotiflacd.engine import MornyeEngine, _successful_provider, normalize_probe
from spotiflacd.errors import (
    AudioProbeError,
    InvalidRequestError,
    SessionBusyError,
    SessionCapacityError,
    SessionNotFoundError,
)
from spotiflacd.main import create_app
from spotiflacd.metadata import (
    MetadataService,
    album_from_search,
    clean_spotify_id,
    track_from_raw,
)
from spotiflacd.models import AudioFormatOut
from spotiflacd.sessions import SessionManager


def make_track(track_id: str = "mocktrack1") -> TrackMetadata:
    return TrackMetadata(
        id=track_id,
        title="Test Tone",
        artists="Mock Artist",
        artist_names=["Mock Artist"],
        album="Mock Album",
        album_artist="Mock Artist",
        isrc="TEST00000001",
        duration_ms=4000,
        track_number=1,
        disc_number=1,
        album_id="mockalbum1",
        artist_id="mockartist1",
        cover_url="https://example.test/cover.jpg",
        external_url=f"https://open.spotify.com/track/{track_id}",
    )


class FakeMetadataClient:
    """Deterministic stand-in for Mornye's Spotify metadata client."""

    async def search_async(self, query: str, limit: int = 20) -> dict:
        if query.lower() in {"missing", "nothing"}:
            return {"tracks": [], "albums": [], "artists": [], "playlists": []}
        track = make_track()
        return {
            "tracks": [track],
            "albums": [
                {
                    "id": "mockalbum1",
                    "name": "Mock Album",
                    "artists": "Mock Artist",
                    "artist_names": ["Mock Artist"],
                    "cover_url": "https://example.test/album.jpg",
                    "external_url": "https://open.spotify.com/album/mockalbum1",
                }
            ],
            "artists": [
                {
                    "id": "mockartist1",
                    "name": "Mock Artist",
                    "cover_url": "https://example.test/artist.jpg",
                    "external_url": "https://open.spotify.com/artist/mockartist1",
                }
            ],
            "playlists": [],
        }

    async def get_track_async(self, track_id: str) -> TrackMetadata:
        if track_id != "mocktrack1":
            raise ValueError("track not found")
        return make_track(track_id)

    async def get_album_tracks_async(self, album_id: str) -> tuple[dict, list]:
        if album_id != "mockalbum1":
            raise ValueError("album not found")
        return (
            {
                "name": "Mock Album",
                "cover_url": "https://example.test/album.jpg",
                "release_date": "2026-01-02",
            },
            [make_track()],
        )

    async def get_artist_profile_async(self, artist_id: str) -> dict:
        if artist_id != "mockartist1":
            raise ValueError("artist not found")
        return {
            "id": artist_id,
            "profile": {"name": "Mock Artist", "biography": "A synthetic test artist."},
            "avatar": "https://example.test/artist.jpg",
        }

    async def get_artist_albums_async(self, artist_id: str) -> tuple[dict, list]:
        if artist_id != "mockartist1":
            raise ValueError("artist not found")
        return {"id": artist_id}, [make_track()]


def make_settings(tmp: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "token": "test-token",
        "data_dir": tmp / "data",
        "temp_dir": tmp / "tmp",
        "services": ("ext:mock",),
        "lossless_quality": "LOSSLESS",
        "hi_res_quality": "HI_RES_LOSSLESS",
        "session_ttl_seconds": 60,
        "max_sessions": 2,
        "max_wait_seconds": 0,
        "download_timeout_seconds": 30,
        "sync_extensions": False,
        "cleanup_interval_seconds": 60,
        "public_url": None,
        "cache_enabled": False,
        "cache_dir": tmp / "cache",
        "cache_ttl_days": 30,
        "cache_max_gb": 20.0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class SidecarTestCase(unittest.IsolatedAsyncioTestCase):
    """Shared app fixture with a fake downloader and fake metadata client."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.payload = b"fLaC" + bytes(range(256)) * 32

        async def fake_download(
            url: str, quality: str, services: tuple[str, ...], dest: Path
        ) -> tuple[Path, str]:
            path = dest / "audio.flac"
            path.write_bytes(self.payload)
            return path, "mock"

        async def fake_probe(path: Path) -> tuple[AudioFormatOut, int]:
            return (
                AudioFormatOut(
                    content_type="flac",
                    codec="flac",
                    container="flac",
                    sample_rate=44100,
                    bit_depth=16,
                    channels=2,
                    bit_rate=900000,
                ),
                4000,
            )

        self.settings = make_settings(self.tmp)
        self.engine = MornyeEngine(
            self.settings, download_fn=fake_download, probe_fn=fake_probe
        )
        self.metadata = MetadataService(client_factory=FakeMetadataClient)
        self.app = create_app(self.settings, engine=self.engine, metadata=self.metadata)
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        self.addAsyncCleanup(self._lifespan.__aexit__, None, None, None)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://spotiflacd:8765"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.auth = {"Authorization": "Bearer test-token"}

    async def test_health_and_authentication(self) -> None:
        health = await self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")

        denied = await self.client.get("/v1/info")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"]["code"], "unauthorized")

        wrong = await self.client.get("/v1/info", headers={"Authorization": "Bearer nope"})
        self.assertEqual(wrong.status_code, 401)

        allowed = await self.client.get("/v1/info", headers=self.auth)
        self.assertEqual(allowed.status_code, 200)
        body = allowed.json()
        self.assertEqual(body["version"], __version__)
        self.assertEqual(body["max_sessions"], 2)
        self.assertEqual(body["storage_mode"], "cache")

    async def test_metadata_endpoints(self) -> None:
        search = await self.client.get("/v1/search?q=tone&limit=5", headers=self.auth)
        self.assertEqual(search.status_code, 200)
        body = search.json()
        self.assertEqual(body["tracks"][0]["id"], "mocktrack1")
        self.assertEqual(body["tracks"][0]["isrc"], "TEST00000001")
        self.assertEqual(body["tracks"][0]["artist_names"], ["Mock Artist"])
        self.assertEqual(body["albums"][0]["name"], "Mock Album")
        self.assertEqual(body["albums"][0]["artist_names"], ["Mock Artist"])
        self.assertEqual(body["artists"][0]["name"], "Mock Artist")

        empty = await self.client.get("/v1/search?q=missing", headers=self.auth)
        self.assertEqual(empty.json(), {"tracks": [], "albums": [], "artists": []})

        track = await self.client.get("/v1/tracks/mocktrack1", headers=self.auth)
        self.assertEqual(track.status_code, 200)
        self.assertEqual(track.json()["title"], "Test Tone")

        missing = await self.client.get("/v1/tracks/nope", headers=self.auth)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")

        album = await self.client.get("/v1/albums/mockalbum1", headers=self.auth)
        self.assertEqual(album.status_code, 200)
        self.assertEqual(len(album.json()["tracks"]), 1)
        self.assertEqual(album.json()["artist_names"], ["Mock Artist"])
        self.assertEqual(album.json()["tracks"][0]["artist_names"], ["Mock Artist"])

        artist = await self.client.get("/v1/artists/mockartist1", headers=self.auth)
        self.assertEqual(artist.status_code, 200)
        self.assertEqual(artist.json()["name"], "Mock Artist")

        albums = await self.client.get("/v1/artists/mockartist1/albums", headers=self.auth)
        self.assertEqual(albums.status_code, 200)
        self.assertEqual(albums.json()[0]["id"], "mockalbum1")
        self.assertEqual(albums.json()[0]["artist_names"], ["Mock Artist"])

        invalid = await self.client.get("/v1/tracks/bad!id", headers=self.auth)
        self.assertEqual(invalid.status_code, 422)

    async def test_stream_full_head_range_and_delete(self) -> None:
        created = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(created.status_code, 200, created.text)
        body = created.json()
        session_id = body["session_id"]
        self.assertEqual(body["mode"], "buffered")
        self.assertEqual(body["provider"], "mock")
        self.assertEqual(body["audio_format"]["codec"], "flac")
        self.assertEqual(body["audio_format"]["bit_depth"], 16)
        self.assertEqual(body["duration_ms"], 4000)
        self.assertEqual(body["url"], f"http://spotiflacd:8765/v1/streams/{session_id}")

        full = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.content, self.payload)
        self.assertEqual(full.headers["accept-ranges"], "bytes")
        self.assertEqual(full.headers["content-type"], "audio/flac")
        self.assertEqual(int(full.headers["content-length"]), len(self.payload))

        head = await self.client.head(f"/v1/streams/{session_id}")
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        self.assertEqual(int(head.headers["content-length"]), len(self.payload))

        partial = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=10-99"}
        )
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, self.payload[10:100])
        self.assertEqual(
            partial.headers["content-range"], f"bytes 10-99/{len(self.payload)}"
        )
        self.assertEqual(int(partial.headers["content-length"]), 90)

        open_ended = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=8000-"}
        )
        self.assertEqual(open_ended.status_code, 206)
        self.assertEqual(open_ended.content, self.payload[8000:])

        suffix = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=-64"}
        )
        self.assertEqual(suffix.status_code, 206)
        self.assertEqual(suffix.content, self.payload[-64:])

        clamped = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=10-999999"}
        )
        self.assertEqual(clamped.status_code, 206)
        self.assertEqual(clamped.content, self.payload[10:])

        for bad_range in ("bytes=999999-", "bytes=50-10", "items=0-1", "bytes=0-1,4-5"):
            bad = await self.client.get(
                f"/v1/streams/{session_id}", headers={"Range": bad_range}
            )
            self.assertEqual(bad.status_code, 416, bad_range)
            self.assertEqual(bad.headers["content-range"], f"bytes */{len(self.payload)}")

        sessions = await self.client.get("/v1/sessions", headers=self.auth)
        self.assertEqual(sessions.status_code, 200)
        self.assertEqual(sessions.json()[0]["requests"], 6)
        self.assertNotIn("file_path", sessions.json()[0])

        deleted = await self.client.delete(f"/v1/sessions/{session_id}", headers=self.auth)
        self.assertEqual(deleted.status_code, 204)
        gone = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(gone.status_code, 404)
        self.assertFalse((self.tmp / "tmp" / session_id).exists())

    async def test_sessions_active_streams_and_forced_delete(self) -> None:
        created = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(created.status_code, 200, created.text)
        session_id = created.json()["session_id"]
        sessions = (await self.client.get("/v1/sessions", headers=self.auth)).json()
        self.assertEqual(sessions[0]["active_streams"], 0)

        session = self.app.state.services.sessions.list_active()[0]
        self.app.state.services.sessions.begin_stream(session)
        self.addCleanup(self.app.state.services.sessions.end_stream, session)
        sessions = (await self.client.get("/v1/sessions", headers=self.auth)).json()
        self.assertEqual(sessions[0]["active_streams"], 1)

        busy = await self.client.delete(f"/v1/sessions/{session_id}", headers=self.auth)
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(busy.json()["error"]["code"], "session_busy")
        still_there = await self.client.get("/v1/sessions", headers=self.auth)
        self.assertEqual(len(still_there.json()), 1)
        self.assertTrue((self.tmp / "tmp" / session_id).exists())

        forced = await self.client.delete(
            f"/v1/sessions/{session_id}?force=true", headers=self.auth
        )
        self.assertEqual(forced.status_code, 204)
        self.assertEqual(
            (await self.client.get("/v1/sessions", headers=self.auth)).json(), []
        )
        self.assertFalse((self.tmp / "tmp" / session_id).exists())

    async def test_stream_validation_and_capacity(self) -> None:
        self.assertEqual(
            (await self.client.post("/v1/streams", json={"track_id": "mocktrack1"})).status_code,
            401,
        )
        bad_quality = await self.client.post(
            "/v1/streams",
            headers=self.auth,
            json={"track_id": "mocktrack1", "quality": "ultra"},
        )
        self.assertEqual(bad_quality.status_code, 422)
        bad_id = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "bad!id"}
        )
        self.assertEqual(bad_id.status_code, 422)
        extra = await self.client.post(
            "/v1/streams",
            headers=self.auth,
            json={"track_id": "mocktrack1", "unexpected": True},
        )
        self.assertEqual(extra.status_code, 422)

        first = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        second = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        third = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(third.status_code, 503)
        self.assertEqual(third.json()["error"]["code"], "capacity_exhausted")
        self.assertEqual(third.headers.get("retry-after"), "5")
        await self.client.delete(f"/v1/sessions/{first.json()['session_id']}", headers=self.auth)
        fourth = await self.client.post(
            "/v1/streams", headers=self.auth, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(fourth.status_code, 200)


class SessionManagerTestCase(unittest.IsolatedAsyncioTestCase):
    """Lifecycle tests that need control over the clock and a blocked download."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.now = 1000.0

    def make_manager(self, download_fn, **overrides: object) -> SessionManager:
        async def fake_probe(path: Path) -> tuple[AudioFormatOut, int]:
            return (
                AudioFormatOut(
                    content_type="flac",
                    codec="flac",
                    container="flac",
                    sample_rate=44100,
                    bit_depth=16,
                    channels=2,
                ),
                4000,
            )

        settings = make_settings(self.tmp, **overrides)
        engine = MornyeEngine(settings, download_fn=download_fn, probe_fn=fake_probe)
        manager = SessionManager(settings, engine, clock=lambda: self.now)
        return manager

    async def test_expiry_and_slot_recovery(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.opus"
            path.write_bytes(b"OggS" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(fake_download, session_ttl_seconds=10, max_sessions=1)
        await manager.prepare_storage()
        session = await manager.create("mocktrack1")
        self.assertTrue(session.file_path.exists())
        with self.assertRaises(SessionCapacityError):
            await manager.create("mocktrack1")
        self.now += 11
        with self.assertRaises(SessionNotFoundError):
            await manager.get(session.session_id)
        self.assertEqual(manager.active_count, 0)
        self.assertFalse(session.directory.exists())
        replacement = await manager.create("mocktrack1")
        self.assertNotEqual(replacement.session_id, session.session_id)
        await manager.close_all()
        self.assertFalse(manager.settings.temp_dir.exists())

    async def test_cancelled_download_releases_slot_and_files(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocked_download(url, quality, services, dest):
            (dest / "partial.part").write_bytes(b"partial")
            started.set()
            await release.wait()
            return dest / "audio.flac", "mock"

        manager = self.make_manager(blocked_download, max_sessions=1)
        await manager.prepare_storage()
        task = asyncio.create_task(manager.create("mocktrack1"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(manager.active_count, 0)
        self.assertEqual(list(manager.settings.temp_dir.iterdir()), [])
        release.set()
        async def fast_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager.engine._download_fn = fast_download
        session = await manager.create("mocktrack1")
        self.assertTrue(session.file_path.exists())
        await manager.close_all()

    async def test_waiting_for_slot_unblocks_when_session_expires(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(
            fake_download,
            session_ttl_seconds=10,
            max_sessions=1,
            max_wait_seconds=2,
        )
        await manager.prepare_storage()
        first = await manager.create("mocktrack1")

        async def advance_clock() -> None:
            await asyncio.sleep(0.15)
            self.now += 11

        advancer = asyncio.create_task(advance_clock())
        second = await manager.create("mocktrack1")
        await advancer
        self.assertNotEqual(second.session_id, first.session_id)
        self.assertEqual(manager.active_count, 1)
        self.assertNotIn(first.session_id, manager._sessions)
        await manager.close_all()

    async def test_cancelled_slot_wait_does_not_consume_capacity(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(
            fake_download, max_sessions=1, max_wait_seconds=5
        )
        await manager.prepare_storage()
        first = await manager.create("mocktrack1")
        waiting = asyncio.create_task(manager.create("mocktrack2"))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        await manager.delete(first.session_id)
        replacement = await manager.create("mocktrack2")
        self.assertEqual(manager.active_count, 1)
        await manager.delete(replacement.session_id)
        self.assertEqual(manager.active_count, 0)
        await manager.close_all()

    async def test_session_ttl_is_refreshed_by_access(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(fake_download, session_ttl_seconds=10)
        await manager.prepare_storage()
        session = await manager.create("mocktrack1")
        self.now += 8
        manager.touch(session)
        self.now += 8
        self.assertFalse(session.is_expired(self.now))
        self.assertEqual(await manager.cleanup_expired(), 0)
        self.now += 3
        self.assertEqual(await manager.cleanup_expired(), 1)
        self.assertNotIn(session.session_id, manager._sessions)
        await manager.close_all()

    async def test_active_stream_is_protected_from_expiry(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(fake_download, session_ttl_seconds=10)
        await manager.prepare_storage()
        session = await manager.create("mocktrack1")
        manager.begin_stream(session)
        self.now += 20
        self.assertFalse(session.is_expired(self.now))
        self.assertEqual(await manager.cleanup_expired(), 0)
        self.assertTrue(session.file_path.exists())
        manager.end_stream(session)
        self.assertEqual(await manager.cleanup_expired(), 1)
        self.assertFalse(session.file_path.exists())
        await manager.close_all()

    async def test_busy_session_requires_forced_delete(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 20)
            return path, "mock"

        manager = self.make_manager(fake_download)
        await manager.prepare_storage()
        session = await manager.create("mocktrack1")
        manager.begin_stream(session)
        with self.assertRaises(SessionBusyError):
            await manager.delete(session.session_id)
        self.assertIn(session.session_id, manager._sessions)
        self.assertEqual(manager.active_count, 1)
        self.assertTrue(session.file_path.exists())
        await manager.delete(session.session_id, force=True)
        self.assertEqual(manager.active_count, 0)
        self.assertFalse(session.file_path.exists())
        await manager.close_all()

    async def test_stale_directories_are_removed_on_startup(self) -> None:
        async def fake_download(url, quality, services, dest):
            return dest / "audio.flac", "mock"

        manager = self.make_manager(fake_download)
        stale = manager.settings.temp_dir / "old-session"
        stale.mkdir(parents=True)
        (stale / "audio.flac").write_bytes(b"stale")
        await manager.prepare_storage()
        self.assertFalse(stale.exists())


class ArtistNamesMetadataTests(unittest.IsolatedAsyncioTestCase):
    """Tests for list-valued artist names in metadata responses."""

    def test_track_and_search_album_artist_names(self) -> None:
        track = track_from_raw(
            {
                "id": "track1",
                "title": "Song",
                "artists": "Tyler, The Creator, Guest",
                "artist_names": ["Tyler, The Creator", "Guest"],
            }
        )
        self.assertEqual(track.artist_names, ["Tyler, The Creator", "Guest"])
        self.assertEqual(track.artists, "Tyler, The Creator, Guest")

        album = album_from_search(
            {
                "id": "album1",
                "name": "Album",
                "artists": "Tyler, The Creator, Guest",
                "artist_names": ["Tyler, The Creator", "Guest"],
            }
        )
        self.assertEqual(album.artist_names, ["Tyler, The Creator", "Guest"])
        self.assertEqual(album.artists, "Tyler, The Creator, Guest")

    def test_artist_names_normalization_and_fallback(self) -> None:
        track = track_from_raw(
            {
                "id": "track1",
                "title": "Song",
                "artists": "Artist",
                "artist_names": ["  Artist  ", "", 7, "Guest"],
            }
        )
        self.assertEqual(track.artist_names, ["Artist", "Guest"])
        for value in ("", "Artist", [], {}):
            raw = {
                "id": "track1",
                "title": "Song",
                "artists": "Artist",
                "artist_names": value,
            }
            self.assertEqual(track_from_raw(raw).artist_names, [])
        self.assertEqual(
            track_from_raw({"id": "track1", "title": "Song", "artists": "Artist"})
            .artist_names,
            [],
        )
        self.assertEqual(
            album_from_search({"id": "album1", "name": "Album"}).artist_names, []
        )

    async def test_album_and_artist_albums_propagate_artist_names(self) -> None:
        raw_track = {
            "id": "track1",
            "title": "Song",
            "artists": "Tyler, The Creator, Guest",
            "artist_names": ["Tyler, The Creator", "Guest"],
            "album": "Album",
            "album_id": "album1",
            "artist_id": "artist1",
        }

        class Client:
            async def get_album_tracks_async(self, album_id: str):
                return {"name": "Album"}, [raw_track]

            async def get_artist_albums_async(self, artist_id: str):
                return {}, [raw_track]

        service = MetadataService(client_factory=Client)
        album = await service.album("album1")
        self.assertEqual(album.artist_names, ["Tyler, The Creator", "Guest"])
        self.assertEqual(album.artists, "Tyler, The Creator, Guest")
        self.assertEqual(
            album.tracks[0].artist_names, ["Tyler, The Creator", "Guest"]
        )
        albums = await service.artist_albums("artist1")
        self.assertEqual(albums[0].artist_names, ["Tyler, The Creator", "Guest"])

        class InfoOnlyClient:
            async def get_album_tracks_async(self, album_id: str):
                return (
                    {
                        "name": "Album",
                        "artist_names": ["Album Artist", "Featured"],
                    },
                    [{"id": "track1", "title": "Song", "artists": "Album Artist"}],
                )

        info_service = MetadataService(client_factory=InfoOnlyClient)
        info_album = await info_service.album("album1")
        self.assertEqual(info_album.artist_names, ["Album Artist", "Featured"])


class LogLevelSettingsTests(unittest.TestCase):
    """Tests for Mornye log level parsing."""

    def _settings(self, value: str | None = None) -> Settings:
        env = {"SPOTIFLACD_TOKEN": "test-token"}
        if value is not None:
            env["SPOTIFLACD_MORNYE_LOG_LEVEL"] = value
        with patch.dict(os.environ, env, clear=True):
            return Settings.from_env()

    def test_default_and_supported_levels(self) -> None:
        self.assertEqual(self._settings().mornye_log_level, logging.WARNING)
        self.assertEqual(self._settings("debug").mornye_log_level, logging.DEBUG)
        self.assertEqual(self._settings("INFO").mornye_log_level, logging.INFO)
        self.assertEqual(self._settings("warning").mornye_log_level, logging.WARNING)
        self.assertEqual(self._settings("error").mornye_log_level, logging.ERROR)

    def test_invalid_level_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._settings("verbose")

    def test_default_service_order_puts_deezer_before_apple(self) -> None:
        settings = self._settings()
        self.assertEqual(
            settings.services,
            (
                "ext:qobuz-web",
                "ext:tidal-web",
                "ext:deezer",
                "ext:amazon",
                "ext:apple-music",
                "ext:beatport",
            ),
        )


class PureHelperTests(unittest.TestCase):
    """Tests for identifier parsing and probe normalization."""

    def test_successful_provider_uses_actual_result(self) -> None:
        client = SimpleNamespace(
            _downloader=SimpleNamespace(
                _last_results={
                    "1": SimpleNamespace(success=False, provider="ext:qobuz-web"),
                    "2": SimpleNamespace(success=True, provider="ext:tidal-web"),
                }
            )
        )
        self.assertEqual(_successful_provider(client), "tidal-web")
        self.assertEqual(_successful_provider(SimpleNamespace()), "unknown")

    def test_clean_spotify_id(self) -> None:
        self.assertEqual(clean_spotify_id("mocktrack1", "track"), "mocktrack1")
        self.assertEqual(
            clean_spotify_id("https://open.spotify.com/track/mocktrack1?si=x", "track"),
            "mocktrack1",
        )
        self.assertEqual(clean_spotify_id("spotify:track:mocktrack1", "track"), "mocktrack1")
        with self.assertRaises(InvalidRequestError):
            clean_spotify_id("https://open.spotify.com/album/mockalbum1", "track")
        with self.assertRaises(InvalidRequestError):
            clean_spotify_id("not a valid id!", "track")

    def test_normalize_probe_flac_and_alac(self) -> None:
        flac = {
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": "flac",
                    "sample_rate": "44100",
                    "channels": 2,
                    "bits_per_raw_sample": "16",
                    "sample_fmt": "s16",
                    "bit_rate": "850000",
                }
            ],
            "format": {"format_name": "flac", "duration": "4.000000", "bit_rate": "850000"},
        }
        audio, duration_ms = normalize_probe(flac, 1000)
        self.assertEqual(audio.content_type, "flac")
        self.assertEqual(audio.codec, "flac")
        self.assertEqual(audio.bit_depth, 16)
        self.assertEqual(audio.sample_rate, 44100)
        self.assertEqual(audio.channels, 2)
        self.assertEqual(duration_ms, 4000)

        alac = {
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": "alac",
                    "sample_rate": "96000",
                    "channels": 2,
                    "bits_per_raw_sample": "24",
                    "sample_fmt": "s32p",
                }
            ],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "213.573"},
        }
        audio, duration_ms = normalize_probe(alac, 1000)
        self.assertEqual(audio.content_type, "m4a")
        self.assertEqual(audio.codec, "alac")
        self.assertEqual(audio.container, "mov")
        self.assertEqual(audio.bit_depth, 24)
        self.assertEqual(duration_ms, 213573)

        with self.assertRaises(AudioProbeError):
            normalize_probe({"streams": [], "format": {}}, 0)


if __name__ == "__main__":
    unittest.main()

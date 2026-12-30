"""Tests for the persistent track cache."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from spotiflacd.cache import TrackCache
from spotiflacd.config import Settings
from spotiflacd.engine import MornyeEngine
from spotiflacd.models import AudioFormatOut
from spotiflacd.sessions import SessionManager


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
        "cache_enabled": True,
        "cache_dir": tmp / "cache",
        "cache_ttl_days": 30,
        "cache_max_gb": 1.0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def audio_format() -> AudioFormatOut:
    return AudioFormatOut(
        content_type="flac",
        codec="flac",
        container="flac",
        sample_rate=44100,
        bit_depth=16,
        channels=2,
    )


class SessionCacheTests(unittest.IsolatedAsyncioTestCase):
    """Verify cache reuse and session cleanup behavior."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.now = 1000.0

    def make_manager(self, download_fn, **overrides: object) -> SessionManager:
        async def fake_probe(path: Path) -> tuple[AudioFormatOut, int]:
            return audio_format(), 4000

        settings = make_settings(self.tmp, **overrides)
        engine = MornyeEngine(settings, download_fn=download_fn, probe_fn=fake_probe)
        return SessionManager(settings, engine, clock=lambda: self.now)

    async def test_reuses_cache_across_sessions(self) -> None:
        calls = 0

        async def fake_download(url, quality, services, dest):
            nonlocal calls
            calls += 1
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 2048)
            return path, "deezer"

        manager = self.make_manager(fake_download)
        await manager.prepare_storage()
        first = await manager.create("mocktrack1", "lossless")
        self.assertEqual(calls, 1)
        self.assertFalse(first.cached)
        cached_file = first.file_path
        self.assertIn("cache", cached_file.parts)
        await manager.delete(first.session_id)
        self.assertTrue(cached_file.exists())

        second = await manager.create("mocktrack1", "lossless")
        self.assertEqual(calls, 1)
        self.assertTrue(second.cached)
        self.assertEqual(second.file_path, cached_file)
        await manager.close_all()
        self.assertTrue(cached_file.exists())

    async def test_quality_is_part_of_cache_key(self) -> None:
        calls = 0

        async def fake_download(url, quality, services, dest):
            nonlocal calls
            calls += 1
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + quality.encode())
            return path, "deezer"

        manager = self.make_manager(fake_download)
        await manager.prepare_storage()
        lossless = await manager.create("mocktrack1", "lossless")
        hi_res = await manager.create("mocktrack1", "hi_res")
        self.assertEqual(calls, 2)
        self.assertNotEqual(lossless.file_path, hi_res.file_path)
        await manager.close_all()

    async def test_corrupt_cache_triggers_new_download(self) -> None:
        calls = 0

        async def fake_download(url, quality, services, dest):
            nonlocal calls
            calls += 1
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 512)
            return path, "deezer"

        manager = self.make_manager(fake_download)
        await manager.prepare_storage()
        first = await manager.create("mocktrack1", "lossless")
        first.file_path.unlink()
        await manager.delete(first.session_id)
        second = await manager.create("mocktrack1", "lossless")
        self.assertEqual(calls, 2)
        self.assertFalse(second.cached)
        await manager.close_all()

    async def test_concurrent_same_track_downloads_once(self) -> None:
        calls = 0

        async def fake_download(url, quality, services, dest):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 512)
            return path, "deezer"

        manager = self.make_manager(fake_download, max_sessions=2)
        await manager.prepare_storage()
        first, second = await asyncio.gather(
            manager.create("mocktrack1", "lossless"),
            manager.create("mocktrack1", "lossless"),
        )
        self.assertEqual(calls, 1)
        self.assertTrue(first.cached or second.cached)
        await manager.close_all()

    async def test_lossy_fallback_is_not_cached(self) -> None:
        calls = 0

        async def fake_download(url, quality, services, dest):
            nonlocal calls
            calls += 1
            path = dest / "audio.m4a"
            path.write_bytes(b"aac" + b"x" * 512)
            return path, "deezer"

        async def fake_probe(path: Path) -> tuple[AudioFormatOut, int]:
            return (
                AudioFormatOut(
                    content_type="m4a",
                    codec="aac",
                    container="mov",
                    sample_rate=44100,
                    bit_depth=16,
                    channels=2,
                ),
                4000,
            )

        settings = make_settings(self.tmp)
        engine = MornyeEngine(settings, download_fn=fake_download, probe_fn=fake_probe)
        manager = SessionManager(settings, engine, clock=lambda: self.now)
        await manager.prepare_storage()
        first = await manager.create("mocktrack1", "lossless")
        second = await manager.create("mocktrack1", "lossless")
        self.assertEqual(calls, 2)
        self.assertFalse(first.cached or second.cached)
        await manager.close_all()

    async def test_disabled_cache_removes_temporary_file(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + b"x" * 512)
            return path, "deezer"

        manager = self.make_manager(fake_download, cache_enabled=False)
        await manager.prepare_storage()
        session = await manager.create("mocktrack1", "lossless")
        self.assertIsNone(manager.cache)
        self.assertFalse(session.cached)
        path = session.file_path
        self.assertTrue(path.exists())
        await manager.delete(session.session_id)
        self.assertFalse(path.exists())


class TrackCacheCleanupTests(unittest.TestCase):
    """Verify TTL and size limits of the persistent cache."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.now = 1000.0

    def put_entry(self, cache: TrackCache, track_id: str, size: int) -> Path:
        source = self.tmp / f"{track_id}.flac"
        source.write_bytes(b"x" * size)
        entry = cache.put(
            track_id,
            "LOSSLESS",
            source,
            provider="deezer",
            audio_format=audio_format(),
            duration_ms=4000,
            size_bytes=size,
        )
        return entry.file_path

    def test_ttl_removes_old_entries(self) -> None:
        settings = make_settings(self.tmp, cache_ttl_days=2)
        cache = TrackCache(settings, clock=lambda: self.now)
        path = self.put_entry(cache, "track1", 1024)
        self.now += 3 * 86400
        self.assertEqual(cache.cleanup(), 1)
        self.assertFalse(path.exists())

    def test_size_limit_removes_least_recently_used(self) -> None:
        settings = make_settings(self.tmp, cache_max_gb=0.00001)
        cache = TrackCache(settings, clock=lambda: self.now)
        first = self.put_entry(cache, "track1", 6000)
        self.now += 10
        second = self.put_entry(cache, "track2", 6000)
        self.now += 10
        cache.get("track1", "LOSSLESS")
        self.assertEqual(cache.cleanup(), 1)
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())

    def test_protected_active_entry_is_not_evicted(self) -> None:
        settings = make_settings(self.tmp, cache_max_gb=0.00001)
        cache = TrackCache(settings, clock=lambda: self.now)
        first = self.put_entry(cache, "track1", 6000)
        self.now += 10
        second = self.put_entry(cache, "track2", 6000)
        self.assertEqual(cache.cleanup(protected={first}), 1)
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())

    def test_cache_keys_cannot_escape_root(self) -> None:
        settings = make_settings(self.tmp)
        cache = TrackCache(settings, clock=lambda: self.now)
        entry_dir = cache._entry_dir("track1", "..")
        self.assertEqual(entry_dir.parent.name, "track1")
        self.assertEqual(entry_dir.name, "_")
        self.assertEqual(entry_dir.resolve().parent.parent, cache.root.resolve())


if __name__ == "__main__":
    unittest.main()

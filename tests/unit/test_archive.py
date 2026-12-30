"""Tests for the permanent archive store and SQLite index."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spotiflacd.archive import ArchiveStore
from spotiflacd.config import Settings
from spotiflacd.engine import MornyeEngine
from spotiflacd.metadata import MetadataService
from spotiflacd.models import AudioFormatOut, TrackOut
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
        "storage_mode": "archive",
        "archive_dir": tmp / "archive",
        "archive_index": tmp / "state" / "archive.sqlite3",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def audio_format(codec: str = "flac") -> AudioFormatOut:
    return AudioFormatOut(
        content_type="flac" if codec == "flac" else "m4a",
        codec=codec,
        container="flac" if codec == "flac" else "mov",
        sample_rate=44100,
        bit_depth=16,
        channels=2,
    )


def sample_track(track_id: str = "track1") -> TrackOut:
    return TrackOut(
        id=track_id,
        title="Test Tone",
        artists="Mock Artist",
        artist_names=["Mock Artist"],
        artist_id="artist1",
        album="Mock Album",
        album_id="album1",
        duration_ms=4000,
        track_number=1,
        disc_number=1,
        release_date="2026-01-02",
    )


class FakeMetadataClient:
    async def get_track_async(self, track_id: str) -> TrackOut:
        if track_id != "track1":
            raise ValueError("track not found")
        return sample_track(track_id)


class ArchiveStoreTests(unittest.TestCase):
    """Verify readable paths, the separate index, and non-destructive behavior."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.settings = make_settings(self.tmp)
        self.store = ArchiveStore(self.settings, clock=lambda: 1000.0)
        self.store.prepare()
        self.payload = b"fLaC" + b"x" * 2048

    def put_track(
        self,
        track_id: str = "track1",
        quality: str = "LOSSLESS",
        track: TrackOut | None = None,
        *,
        data: bytes | None = None,
        include_metadata: bool = True,
    ):
        source = self.tmp / f"{track_id}-{quality}.flac"
        source.write_bytes(self.payload if data is None else data)
        resolved_track = (
            track
            if track is not None
            else sample_track(track_id) if include_metadata else None
        )
        return self.store.put(
            track_id,
            quality,
            source,
            provider="deezer",
            audio_format=audio_format(),
            duration_ms=4000,
            size_bytes=source.stat().st_size,
            track=resolved_track,
        )

    def test_readable_layout_and_separate_index(self) -> None:
        entry = self.put_track()
        expected = (
            self.tmp
            / "archive"
            / "Mock Artist"
            / "Mock Album (2026)"
            / "01 - Test Tone [track1] [lossless].flac"
        )
        self.assertEqual(entry.file_path, expected)
        self.assertTrue(expected.is_file())
        self.assertFalse((expected.parent / "metadata.json").exists())
        self.assertEqual(entry.provider, "deezer")
        self.assertEqual(self.store.get("track1", "LOSSLESS").file_path, expected)

        with sqlite3.connect(self.tmp / "state" / "archive.sqlite3") as connection:
            row = connection.execute(
                "SELECT * FROM archive_entries WHERE track_id = ?", ("track1",)
            ).fetchone()
        self.assertIsNotNone(row)
        relative_path = row[2]
        self.assertEqual(
            relative_path,
            "Mock Artist/Mock Album (2026)/01 - Test Tone [track1] [lossless].flac",
        )
        self.assertFalse(Path(relative_path).is_absolute())
        self.assertEqual(row[3], "deezer")
        self.assertEqual(row[7], "Test Tone")
        self.assertEqual(row[8], "Mock Artist")
        self.assertEqual(row[9], '["Mock Artist"]')
        self.assertEqual(row[10], "Mock Album")
        self.assertEqual(row[11], "album1")

    def test_persists_across_store_instances_and_index_move(self) -> None:
        entry = self.put_track()
        moved_root = self.tmp / "moved-archive"
        moved_index = self.tmp / "moved-state" / "archive.sqlite3"
        moved_index.parent.mkdir(exist_ok=True)
        shutil.move(str(self.tmp / "archive"), str(moved_root))
        shutil.move(str(self.tmp / "state" / "archive.sqlite3"), str(moved_index))
        moved_settings = make_settings(
            self.tmp, archive_dir=moved_root, archive_index=moved_index
        )
        moved = ArchiveStore(moved_settings)
        moved.prepare()
        loaded = moved.get("track1", "LOSSLESS")
        self.assertIsNotNone(loaded)
        self.assertEqual(
            loaded.file_path,
            moved_root / "Mock Artist" / "Mock Album (2026)" / entry.file_path.name,
        )

    def test_sanitizes_paths_and_handles_multidisc_quality_variants(self) -> None:
        track = TrackOut(
            id="track2",
            title="A/Title: with *bad* characters?" + " long" * 80,
            artists="AC/DC: *?",
            artist_names=["../AC/DC: *?"],
            album="CON",
            release_date="",
            track_number=3,
            disc_number=2,
        )
        lossless = self.put_track("track2", "LOSSLESS", track)
        hi_res = self.put_track("track2", "HI_RES_LOSSLESS", track)
        self.assertNotEqual(lossless.file_path, hi_res.file_path)
        self.assertTrue(lossless.file_path.is_file())
        self.assertTrue(hi_res.file_path.is_file())
        self.assertIn("Disc 2", lossless.file_path.parts)
        self.assertTrue(lossless.file_path.name.startswith("2-03 - "))
        self.assertIn("[track2] [lossless]", lossless.file_path.name)
        self.assertIn("[track2] [hi-res-lossless]", hi_res.file_path.name)
        self.assertLessEqual(len(lossless.file_path.name.encode("utf-8")), 240)
        self.assertNotIn("..", lossless.file_path.parts)
        self.assertEqual(
            lossless.file_path.resolve()
            .relative_to((self.tmp / "archive").resolve())
            .parts[0],
            "_AC_DC_ _",
        )
        for part in lossless.file_path.relative_to(self.tmp / "archive").parts:
            self.assertLessEqual(len(part.encode("utf-8")), 255, part)
            for forbidden in '<>:"|?*':
                self.assertNotIn(forbidden, part)

    def test_missing_metadata_uses_fallback_folders(self) -> None:
        entry = self.put_track("track3", "LOSSLESS", include_metadata=False)
        self.assertEqual(
            entry.file_path,
            self.tmp
            / "archive"
            / "Unknown Artist"
            / "Unknown Album"
            / "Unknown Title [track3] [lossless].flac",
        )

    def test_existing_valid_entry_is_reused_without_overwriting(self) -> None:
        original = self.put_track(data=b"original")
        replacement = self.tmp / "replacement.flac"
        replacement.write_bytes(b"replacement")
        entry = self.store.put(
            "track1",
            "LOSSLESS",
            replacement,
            provider="other",
            audio_format=audio_format(),
            duration_ms=99,
            size_bytes=replacement.stat().st_size,
            track=sample_track(),
        )
        self.assertEqual(entry.file_path, original.file_path)
        self.assertEqual(original.file_path.read_bytes(), b"original")
        self.assertTrue(replacement.exists())

    def test_corrupt_entry_is_quarantined_on_redownload_not_deleted(self) -> None:
        original = self.put_track()
        original.file_path.write_bytes(b"broken")
        self.assertIsNone(self.store.get("track1", "LOSSLESS"))
        self.assertTrue(original.file_path.exists())
        replaced = self.put_track(data=b"replacement")
        self.assertEqual(replaced.file_path, original.file_path)
        self.assertEqual(original.file_path.read_bytes(), b"replacement")
        quarantine = list((self.tmp / "state" / "quarantine").iterdir())
        self.assertEqual(len(quarantine), 1)
        self.assertEqual(quarantine[0].read_bytes(), b"broken")
        self.assertEqual(self.store.get("track1", "LOSSLESS").file_path, replaced.file_path)

    def test_missing_file_does_not_remove_index_or_other_files(self) -> None:
        entry = self.put_track()
        entry.file_path.unlink()
        self.assertIsNone(self.store.get("track1", "LOSSLESS"))
        with sqlite3.connect(self.tmp / "state" / "archive.sqlite3") as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM archive_entries WHERE track_id = 'track1'"
            ).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(self.store.cleanup(), 0)

    def test_cleanup_never_deletes_archived_entries(self) -> None:
        entry = self.put_track()
        self.assertEqual(self.store.cleanup(protected=set()), 0)
        self.assertTrue(entry.file_path.exists())
        self.assertIsNotNone(self.store.get("track1", "LOSSLESS"))

    def test_pending_entry_is_recovered_after_crash(self) -> None:
        entry = self.put_track()
        with sqlite3.connect(self.tmp / "state" / "archive.sqlite3") as connection:
            connection.execute(
                "UPDATE archive_entries SET status = 'pending' WHERE track_id = 'track1'"
            )
            connection.commit()
        recovered = ArchiveStore(self.settings)
        recovered.prepare()
        with sqlite3.connect(self.tmp / "state" / "archive.sqlite3") as connection:
            status = connection.execute(
                "SELECT status FROM archive_entries WHERE track_id = 'track1'"
            ).fetchone()[0]
        self.assertEqual(status, "ready")
        self.assertEqual(recovered.get("track1", "LOSSLESS").file_path, entry.file_path)

    def test_existing_orphan_file_is_not_overwritten(self) -> None:
        target = (
            self.tmp
            / "archive"
            / "Mock Artist"
            / "Mock Album (2026)"
            / "01 - Test Tone [track1] [lossless].flac"
        )
        target.parent.mkdir(parents=True)
        target.write_bytes(b"orphan")
        entry = self.put_track(data=b"new")
        self.assertEqual(target.read_bytes(), b"orphan")
        self.assertNotEqual(entry.file_path, target)
        self.assertIn(" (2)", entry.file_path.name)
        self.assertEqual(entry.file_path.read_bytes(), b"new")


class ArchiveSessionTests(unittest.IsolatedAsyncioTestCase):
    """Verify session reuse and non-deletion with the archive store."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.now = 1000.0
        self.calls = 0

        async def fake_download(url, quality, services, dest):
            self.calls += 1
            path = dest / "audio.flac"
            path.write_bytes(b"fLaC" + quality.encode() + b"x" * 512)
            return path, "deezer"

        async def fake_probe(path: Path):
            return audio_format(), 4000

        self.settings = make_settings(self.tmp)
        self.engine = MornyeEngine(
            self.settings, download_fn=fake_download, probe_fn=fake_probe
        )
        self.metadata = MetadataService(client_factory=FakeMetadataClient)
        self.manager = SessionManager(
            self.settings,
            self.engine,
            metadata=self.metadata,
            clock=lambda: self.now,
        )

    async def test_archived_track_is_reused_and_never_evicted(self) -> None:
        await self.manager.prepare_storage()
        first = await self.manager.create("track1", "lossless")
        self.assertEqual(self.calls, 1)
        self.assertIsNone(first.directory)
        path = first.file_path
        self.assertIn("Mock Artist", path.parts)
        self.assertEqual(path.parent.name, "Mock Album (2026)")
        self.assertTrue(path.is_file())
        await self.manager.delete(first.session_id)
        self.assertTrue(path.is_file())

        second = await self.manager.create("track1", "lossless")
        self.assertEqual(self.calls, 1)
        self.assertTrue(second.cached)
        self.assertEqual(second.file_path, path)
        await self.manager.delete(second.session_id)

        self.now += 365 * 86400
        self.assertEqual(await self.manager.cleanup_cache(), 0)
        self.assertTrue(path.is_file())

        restarted = SessionManager(
            self.settings,
            self.engine,
            metadata=self.metadata,
            clock=lambda: self.now,
        )
        await restarted.prepare_storage()
        third = await restarted.create("track1", "lossless")
        self.assertEqual(self.calls, 1)
        self.assertEqual(third.file_path, path)
        await restarted.close_all()
        self.assertTrue(path.is_file())
        self.assertFalse(self.settings.archive_index == self.settings.cache_dir)

    async def test_metadata_failure_falls_back_and_playback_succeeds(self) -> None:
        await self.manager.prepare_storage()
        session = await self.manager.create("othertrack", "lossless")
        self.assertEqual(self.calls, 1)
        self.assertIn("Unknown Artist", session.file_path.parts)
        self.assertTrue(session.file_path.is_file())
        await self.manager.close_all()
        self.assertTrue(session.file_path.is_file())

    async def test_metadata_timeout_uses_fallback_and_keeps_playback(self) -> None:
        class SlowMetadata:
            async def track(self, track_id: str) -> TrackOut:
                await asyncio.sleep(1)
                return sample_track(track_id)

        manager = SessionManager(
            self.settings,
            self.engine,
            metadata=SlowMetadata(),  # type: ignore[arg-type]
            clock=lambda: self.now,
        )
        with patch("spotiflacd.sessions._ARCHIVE_METADATA_TIMEOUT_SECONDS", 0.01):
            await manager.prepare_storage()
            session = await manager.create("track1", "lossless")
        self.assertEqual(self.calls, 1)
        self.assertIn("Unknown Artist", session.file_path.parts)
        self.assertTrue(session.file_path.is_file())
        await manager.close_all()
        self.assertTrue(session.file_path.is_file())

    async def test_lossy_fallback_is_not_archived(self) -> None:
        async def fake_download(url, quality, services, dest):
            path = dest / "audio.m4a"
            path.write_bytes(b"aac" + b"x" * 512)
            return path, "deezer"

        async def fake_probe(path: Path):
            return audio_format("aac"), 4000

        manager = SessionManager(
            self.settings,
            MornyeEngine(self.settings, download_fn=fake_download, probe_fn=fake_probe),
            metadata=self.metadata,
            clock=lambda: self.now,
        )
        await manager.prepare_storage()
        session = await manager.create("track1", "lossless")
        self.assertIn(self.settings.temp_dir, session.file_path.parents)
        await manager.close_all()
        archived = list((self.settings.archive_dir).rglob("*.m4a"))
        self.assertEqual(archived, [])


class StorageConfigTests(unittest.TestCase):
    """Verify storage mode and archive path environment validation."""

    def test_defaults_to_cache_mode(self) -> None:
        with patch.dict(
            "os.environ", {"SPOTIFLACD_TOKEN": "secret"}, clear=True
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.storage_mode, "cache")
        self.assertEqual(settings.archive_dir, Path("/data/archive"))
        self.assertEqual(
            settings.archive_index, Path("/data/state/archive.sqlite3")
        )

    def test_archive_mode_reads_custom_paths(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "SPOTIFLACD_TOKEN": "secret",
                "SPOTIFLACD_STORAGE_MODE": "ARCHIVE",
                "SPOTIFLACD_ARCHIVE_DIR": "/music/library",
                "SPOTIFLACD_ARCHIVE_INDEX": "/state/index.sqlite3",
            },
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.storage_mode, "archive")
        self.assertEqual(settings.archive_dir, Path("/music/library"))
        self.assertEqual(settings.archive_index, Path("/state/index.sqlite3"))

    def test_invalid_storage_mode_is_rejected(self) -> None:
        with patch.dict(
            "os.environ",
            {"SPOTIFLACD_TOKEN": "secret", "SPOTIFLACD_STORAGE_MODE": "mixed"},
            clear=True,
        ):
            with self.assertRaises(ValueError):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()

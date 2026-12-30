"""Tests for opt-in progressive FLAC streaming."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from spotiflacd.archive import ArchiveStore
from spotiflacd.config import Settings
from spotiflacd.engine import MornyeEngine
from spotiflacd.errors import AudioProbeError
from spotiflacd.main import create_app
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
        "storage_mode": "cache",
        "archive_dir": tmp / "archive",
        "archive_index": tmp / "state" / "archive.sqlite3",
        "progressive_streaming": True,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def audio_format(codec: str = "flac") -> AudioFormatOut:
    if codec == "flac":
        return AudioFormatOut(
            content_type="flac",
            codec="flac",
            container="flac",
            sample_rate=44100,
            bit_depth=16,
            channels=2,
        )
    return AudioFormatOut(
        content_type="m4a",
        codec="aac",
        container="mov",
        sample_rate=44100,
        bit_depth=16,
        channels=2,
    )


class FakeMetadataClient:
    async def get_track_async(self, track_id: str) -> TrackOut:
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


class SlowDownload:
    """Writes a growing FLAC part file, then releases the final file."""

    def __init__(self, *, fail_after_release: bool = False) -> None:
        self.first = b"fLaC" + b"A" * 2048
        self.rest = b"B" * 4096
        self.full = self.first + self.rest
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.fail_after_release = fail_after_release
        self.calls = 0

    async def __call__(self, url: str, quality: str, services, dest: Path):
        self.calls += 1
        part = dest / "audio.flac.part"
        try:
            with part.open("wb") as handle:
                handle.write(self.first)
                handle.flush()
            self.started.set()
            await self.release.wait()
            if self.fail_after_release:
                raise RuntimeError("provider failed after partial")
            with part.open("ab") as handle:
                handle.write(self.rest)
                handle.flush()
            final = dest / "audio.flac"
            os.replace(part, final)
            return final, "mock"
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class ProgressiveSessionTests(unittest.IsolatedAsyncioTestCase):
    """Verify lifecycle, fallback, cancellation, and final persistence."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.now = 1000.0

    def make_manager(
        self,
        download_fn,
        *,
        probe_fn=None,
        metadata: MetadataService | None = None,
        **overrides: object,
    ) -> SessionManager:
        async def default_probe(path: Path):
            if path.suffix == ".m4a":
                return audio_format("aac"), 4000
            return audio_format(), 4000

        settings = make_settings(self.tmp, **overrides)
        engine = MornyeEngine(
            settings,
            download_fn=download_fn,
            probe_fn=probe_fn or default_probe,
        )
        manager = SessionManager(settings, engine, metadata=metadata, clock=lambda: self.now)
        self.addAsyncCleanup(manager.close_all)
        return manager

    async def test_disabled_progressive_waits_for_complete_download(self) -> None:
        download = SlowDownload()
        manager = self.make_manager(download, progressive_streaming=False)
        await manager.prepare_storage()
        create = asyncio.create_task(manager.create("track1", "lossless"))
        await download.started.wait()
        await asyncio.sleep(0.05)
        self.assertFalse(create.done())
        download.release.set()
        session = await asyncio.wait_for(create, 1)
        self.assertFalse(session.progressive)
        self.assertTrue(session.complete)
        self.assertGreater(session.size_bytes, 0)
        self.assertEqual(session.file_path.read_bytes(), download.full)

    async def test_progressive_returns_before_complete_and_reuses_cache(self) -> None:
        download = SlowDownload()
        manager = self.make_manager(download)
        await manager.prepare_storage()
        create = asyncio.create_task(manager.create("track1", "lossless"))
        await download.started.wait()
        session = await asyncio.wait_for(create, 1)
        self.assertTrue(session.progressive)
        self.assertFalse(session.complete)
        self.assertFalse(session.finished.is_set())
        self.assertEqual(session.size_bytes, 0)
        self.assertTrue(session.file_path.name.endswith(".flac.part"))
        self.assertEqual(download.calls, 1)
        self.assertEqual(manager.active_count, 1)

        download.release.set()
        await asyncio.wait_for(session.finished.wait(), 1)
        self.assertTrue(session.complete)
        self.assertEqual(session.size_bytes, len(download.full))
        self.assertEqual(session.file_path.read_bytes(), download.full)
        self.assertIn(self.tmp / "cache", session.file_path.parents)
        self.assertIsNone(session.directory)
        self.assertFalse(session.error_code)

        await manager.delete(session.session_id)
        self.assertTrue(session.file_path.is_file())
        second = await asyncio.wait_for(manager.create("track1", "lossless"), 1)
        self.assertEqual(download.calls, 1)
        self.assertTrue(second.cached)
        self.assertEqual(second.file_path, session.file_path)

    async def test_non_probeable_m4a_keeps_buffered_path(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def download_m4a(url, quality, services, dest: Path):
            part = dest / "audio.m4a.part"
            part.write_bytes(b"aac" + b"A" * 512)
            started.set()
            await release.wait()
            with part.open("ab") as handle:
                handle.write(b"B" * 512)
            final = dest / "audio.m4a"
            os.replace(part, final)
            return final, "mock"

        manager = self.make_manager(download_m4a)
        await manager.prepare_storage()
        create = asyncio.create_task(manager.create("track1", "lossless"))
        await started.wait()
        await asyncio.sleep(0.05)
        self.assertFalse(create.done())
        release.set()
        session = await asyncio.wait_for(create, 1)
        self.assertFalse(session.progressive)
        self.assertTrue(session.complete)
        self.assertTrue(session.file_path.name.endswith(".m4a"))

    async def test_probe_failure_waits_then_uses_buffered_path(self) -> None:
        download = SlowDownload()
        probes = 0

        async def probe(path: Path):
            nonlocal probes
            probes += 1
            if path.name.startswith(".probe-"):
                raise AudioProbeError("header not ready")
            return audio_format(), 4000

        manager = self.make_manager(download, probe_fn=probe)
        await manager.prepare_storage()
        create = asyncio.create_task(manager.create("track1", "lossless"))
        await download.started.wait()
        await asyncio.sleep(0.05)
        self.assertFalse(create.done())
        self.assertGreaterEqual(probes, 1)
        download.release.set()
        session = await asyncio.wait_for(create, 1)
        self.assertFalse(session.progressive)
        self.assertTrue(session.complete)

    async def test_failure_after_progressive_exposure_marks_session_error(self) -> None:
        download = SlowDownload(fail_after_release=True)
        manager = self.make_manager(download)
        await manager.prepare_storage()
        session = await manager.create("track1", "lossless")
        self.assertTrue(session.progressive)
        download.release.set()
        await asyncio.wait_for(session.finished.wait(), 1)
        self.assertEqual(session.error_code, "download_failed")
        self.assertEqual(session.error_status, 502)
        self.assertFalse(session.complete)
        await manager.delete(session.session_id)
        self.assertEqual(manager.active_count, 0)
        self.assertFalse(session.directory.exists())

        async def fast_download(url, quality, services, dest: Path):
            final = dest / "audio.flac"
            final.write_bytes(b"fLaC" + b"x" * 64)
            return final, "mock"

        manager.engine._download_fn = fast_download
        replacement = await manager.create("track1", "lossless")
        self.assertTrue(replacement.complete)

    async def test_delete_during_download_cancels_task_and_releases_lock(self) -> None:
        download = SlowDownload()
        manager = self.make_manager(download)
        await manager.prepare_storage()
        session = await manager.create("track1", "lossless")
        self.assertTrue(session.progressive)
        await manager.delete(session.session_id)
        await asyncio.wait_for(download.cancelled.wait(), 1)
        self.assertEqual(manager.active_count, 0)
        self.assertFalse(session.directory.exists())

        async def fast_download(url, quality, services, dest: Path):
            final = dest / "audio.flac"
            final.write_bytes(b"fLaC" + b"x" * 64)
            return final, "mock"

        manager.engine._download_fn = fast_download
        replacement = await asyncio.wait_for(manager.create("track1", "lossless"), 1)
        self.assertTrue(replacement.complete)

    async def test_concurrent_same_key_waits_and_reuses_completed_entry(self) -> None:
        download = SlowDownload()
        manager = self.make_manager(download)
        await manager.prepare_storage()
        first = await manager.create("track1", "lossless")
        second = asyncio.create_task(manager.create("track1", "lossless"))
        await asyncio.sleep(0.05)
        self.assertFalse(second.done())
        download.release.set()
        await asyncio.wait_for(first.finished.wait(), 1)
        reused = await asyncio.wait_for(second, 1)
        self.assertEqual(download.calls, 1)
        self.assertTrue(reused.cached)
        self.assertEqual(reused.file_path, first.file_path)

    async def test_downloading_session_does_not_expire(self) -> None:
        download = SlowDownload()
        manager = self.make_manager(download, session_ttl_seconds=10)
        await manager.prepare_storage()
        session = await manager.create("track1", "lossless")
        self.now += 20
        self.assertEqual(await manager.cleanup_expired(), 0)
        self.assertIn(session.session_id, manager._sessions)
        download.release.set()
        await asyncio.wait_for(session.finished.wait(), 1)
        self.now += 11
        self.assertEqual(await manager.cleanup_expired(), 1)
        self.assertNotIn(session.session_id, manager._sessions)

    async def test_progressive_archive_persists_readable_file(self) -> None:
        download = SlowDownload()
        metadata = MetadataService(client_factory=FakeMetadataClient)
        manager = self.make_manager(
            download,
            metadata=metadata,
            storage_mode="archive",
            archive_dir=self.tmp / "archive",
            archive_index=self.tmp / "state" / "archive.sqlite3",
        )
        await manager.prepare_storage()
        session = await manager.create("track1", "lossless")
        self.assertTrue(session.progressive)
        with session.file_path.open("rb") as active_stream:
            download.release.set()
            await asyncio.wait_for(session.finished.wait(), 1)
            self.assertTrue(session.complete)
            self.assertIn(self.tmp / "archive", session.file_path.parents)
            self.assertEqual(
                session.file_path.name, "01 - Test Tone [track1] [lossless].flac"
            )
            self.assertEqual(session.file_path.read_bytes(), download.full)
            active_stream.seek(0)
            self.assertEqual(active_stream.read(), download.full)
        loaded = ArchiveStore(manager.settings).get("track1", "LOSSLESS")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.file_path, session.file_path)

    async def test_cancelled_create_while_waiting_for_probe_cleans_up(self) -> None:
        download = SlowDownload()

        async def failing_probe(path: Path):
            raise AudioProbeError("not ready")

        manager = self.make_manager(download, probe_fn=failing_probe)
        await manager.prepare_storage()
        create = asyncio.create_task(manager.create("track1", "lossless"))
        await download.started.wait()
        await asyncio.sleep(0.05)
        create.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await create
        await asyncio.wait_for(download.cancelled.wait(), 1)
        self.assertEqual(manager.active_count, 0)
        self.assertEqual(list((self.tmp / "tmp").iterdir()), [])
        await manager.close_all()


class ProgressiveHttpTests(unittest.IsolatedAsyncioTestCase):
    """Verify progressive HTTP semantics and error responses through the app."""

    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.download = SlowDownload()

        async def fake_probe(path: Path):
            return audio_format(), 4000

        self.settings = make_settings(self.tmp)
        self.engine = MornyeEngine(
            self.settings, download_fn=self.download, probe_fn=fake_probe
        )
        self.app = create_app(
            self.settings,
            engine=self.engine,
            metadata=MetadataService(client_factory=FakeMetadataClient),
        )
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        self.addAsyncCleanup(self._lifespan.__aexit__, None, None, None)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://spotiflacd:8765",
        )
        self.addAsyncCleanup(self.client.aclose)
        self.auth = {"Authorization": "Bearer test-token"}

    async def _create(self) -> dict:
        response = await self.client.post(
            "/v1/streams",
            headers=self.auth,
            json={"track_id": "track1", "quality": "lossless"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_http_range_waits_for_completion(self) -> None:
        created = await self._create()
        self.assertEqual(created["size_bytes"], 0)
        session_id = created["session_id"]
        request = asyncio.create_task(
            self.client.get(
                f"/v1/streams/{session_id}",
                headers={"Range": "bytes=10-19"},
            )
        )
        await asyncio.sleep(0.05)
        self.assertFalse(request.done())
        self.download.release.set()
        response = await asyncio.wait_for(request, 2)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, self.download.full[10:20])
        self.assertEqual(
            response.headers["content-range"],
            f"bytes 10-19/{len(self.download.full)}",
        )
        self.assertEqual(response.headers["accept-ranges"], "bytes")

    async def test_http_full_get_streams_before_download_completes(self) -> None:
        created = await self._create()
        session_id = created["session_id"]
        request = asyncio.create_task(
            self.client.get(
                f"/v1/streams/{session_id}",
                headers={"Range": "bytes=0-1023"},
            )
        )
        await asyncio.sleep(0.05)
        self.assertFalse(request.done())
        self.download.release.set()
        response = await asyncio.wait_for(request, 2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.download.full)
        self.assertEqual(response.headers["accept-ranges"], "none")
        self.assertNotIn("content-length", response.headers)

    async def test_http_head_and_full_get_wait_then_serve_complete_file(self) -> None:
        created = await self._create()
        session_id = created["session_id"]
        head_task = asyncio.create_task(
            self.client.head(f"/v1/streams/{session_id}")
        )
        await asyncio.sleep(0.05)
        self.assertFalse(head_task.done())
        self.download.release.set()
        head = await asyncio.wait_for(head_task, 2)
        self.assertEqual(head.status_code, 200)
        self.assertEqual(int(head.headers["content-length"]), len(self.download.full))

        full = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.content, self.download.full)

    async def test_failed_progressive_download_returns_error(self) -> None:
        self.download.fail_after_release = True
        created = await self._create()
        self.download.release.set()
        session = self.app.state.services.sessions._sessions[created["session_id"]]
        await asyncio.wait_for(session.finished.wait(), 1)
        response = await self.client.get(f"/v1/streams/{created['session_id']}")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "download_failed")

    async def test_info_reports_progressive_flag(self) -> None:
        info = await self.client.get("/v1/info", headers=self.auth)
        self.assertEqual(info.status_code, 200)
        self.assertTrue(info.json()["progressive_streaming"])

    def test_progressive_env_defaults_off(self) -> None:
        with patch.dict(
            os.environ, {"SPOTIFLACD_TOKEN": "secret"}, clear=True
        ):
            settings = Settings.from_env()
        self.assertFalse(settings.progressive_streaming)
        with patch.dict(
            os.environ,
            {
                "SPOTIFLACD_TOKEN": "secret",
                "SPOTIFLACD_PROGRESSIVE_STREAMING": "yes",
            },
            clear=True,
        ):
            self.assertTrue(Settings.from_env().progressive_streaming)


if __name__ == "__main__":
    unittest.main()

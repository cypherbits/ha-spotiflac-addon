"""End-to-end tests against a running spotiflacd container and mock registry."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import time
import unittest
from pathlib import Path

import httpx

BASE_URL = os.getenv("SPOTIFLACD_TEST_URL", "http://sidecar:8765").rstrip("/")
ARCHIVE_URL = os.getenv(
    "SPOTIFLACD_ARCHIVE_TEST_URL", "http://sidecar-archive:8765"
).rstrip("/")
ARCHIVE_ROOT = Path(os.getenv("SPOTIFLACD_ARCHIVE_ROOT", "/archive-data"))
BUFFERED_URL = os.getenv(
    "SPOTIFLACD_BUFFERED_TEST_URL", "http://sidecar-buffered:8765"
).rstrip("/")
PROGRESSIVE_URL = os.getenv(
    "SPOTIFLACD_PROGRESSIVE_TEST_URL", "http://sidecar-progressive:8765"
).rstrip("/")
TOKEN = os.getenv("SPOTIFLACD_TOKEN", "test-token")
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class SidecarEndToEndTests(unittest.IsolatedAsyncioTestCase):
    """Exercise real extension installation, Mornye downloads, and HTTP streaming."""

    async def asyncSetUp(self) -> None:
        self.client = httpx.AsyncClient(base_url=BASE_URL, timeout=60.0)
        self.addAsyncCleanup(self.client.aclose)
        await self._delete_all_sessions()

    async def _delete_all_sessions(self) -> None:
        response = await self.client.get("/v1/sessions", headers=AUTH)
        if response.status_code != 200:
            return
        for session in response.json():
            await self.client.delete(
                f"/v1/sessions/{session['session_id']}", headers=AUTH
            )

    async def _create_stream(self, track_id: str = "mocktrack1") -> dict:
        response = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": track_id, "quality": "lossless"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_01_health_authentication_and_info(self) -> None:
        health = await self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["service"], "spotiflacd")

        denied = await self.client.get("/v1/info")
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"]["code"], "unauthorized")

        info = await self.client.get("/v1/info", headers=AUTH)
        self.assertEqual(info.status_code, 200, info.text)
        body = info.json()
        self.assertEqual(body["service"], "spotiflacd")
        self.assertIsNotNone(body["mornye_version"])
        self.assertTrue(body["metadata_ready"])
        provider_ids = {item["id"] for item in body["providers"]}
        self.assertIn("mock", provider_ids)
        self.assertIn("utilities", provider_ids)
        mock = next(item for item in body["providers"] if item["id"] == "mock")
        self.assertTrue(mock["download_provider"])
        self.assertEqual(body["storage_mode"], "cache")

    async def test_02_catalog_metadata(self) -> None:
        search = await self.client.get(
            "/v1/search", headers=AUTH, params={"q": "test tone", "limit": 5}
        )
        self.assertEqual(search.status_code, 200, search.text)
        body = search.json()
        self.assertEqual([track["id"] for track in body["tracks"]], ["mocktrack1"])
        self.assertEqual(body["tracks"][0]["title"], "Test Tone")
        self.assertEqual(body["tracks"][0]["isrc"], "TEST00000001")
        self.assertEqual(body["albums"][0]["id"], "mockalbum1")
        self.assertEqual(body["artists"][0]["id"], "mockartist1")

        empty = await self.client.get(
            "/v1/search", headers=AUTH, params={"q": "no such track"}
        )
        self.assertEqual(empty.json(), {"tracks": [], "albums": [], "artists": []})

        track = await self.client.get("/v1/tracks/mocktrack1", headers=AUTH)
        self.assertEqual(track.status_code, 200)
        self.assertEqual(track.json()["duration_ms"], 4000)
        self.assertEqual(track.json()["album_id"], "mockalbum1")

        album = await self.client.get("/v1/albums/mockalbum1", headers=AUTH)
        self.assertEqual(album.status_code, 200)
        self.assertEqual(album.json()["name"], "Mock Album")
        self.assertEqual(len(album.json()["tracks"]), 1)

        artist = await self.client.get("/v1/artists/mockartist1", headers=AUTH)
        self.assertEqual(artist.status_code, 200)
        self.assertEqual(artist.json()["biography"], "A synthetic test artist.")

        albums = await self.client.get("/v1/artists/mockartist1/albums", headers=AUTH)
        self.assertEqual(albums.status_code, 200)
        self.assertEqual([item["id"] for item in albums.json()], ["mockalbum1"])

        missing = await self.client.get("/v1/tracks/unknowntrack", headers=AUTH)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")
        invalid = await self.client.get("/v1/tracks/bad!id", headers=AUTH)
        self.assertEqual(invalid.status_code, 422)

    async def test_03_real_download_http_ranges_and_ffmpeg(self) -> None:
        created = await self._create_stream()
        self.assertEqual(created["mode"], "buffered")
        self.assertEqual(created["provider"], "mock")
        self.assertEqual(created["audio_format"]["codec"], "flac")
        self.assertEqual(created["audio_format"]["content_type"], "flac")
        self.assertEqual(created["audio_format"]["sample_rate"], 44100)
        self.assertEqual(created["audio_format"]["bit_depth"], 16)
        self.assertEqual(created["audio_format"]["channels"], 2)
        self.assertGreaterEqual(created["duration_ms"], 3900)
        self.assertLessEqual(created["duration_ms"], 4100)
        self.assertGreater(created["size_bytes"], 10_000)
        session_id = created["session_id"]
        stream_url = created["url"]

        full = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(full.status_code, 200)
        self.assertTrue(full.content.startswith(b"fLaC"))
        self.assertEqual(len(full.content), created["size_bytes"])
        self.assertEqual(full.headers["content-type"], "audio/flac")
        self.assertEqual(full.headers["accept-ranges"], "bytes")

        partial = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=0-1023"}
        )
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, full.content[:1024])
        self.assertEqual(partial.headers["content-range"], f"bytes 0-1023/{len(full.content)}")

        head = await self.client.head(f"/v1/streams/{session_id}")
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        self.assertEqual(int(head.headers["content-length"]), len(full.content))

        bad_range = await self.client.get(
            f"/v1/streams/{session_id}", headers={"Range": "bytes=99999999-"}
        )
        self.assertEqual(bad_range.status_code, 416)
        self.assertEqual(bad_range.headers["content-range"], f"bytes */{len(full.content)}")

        ffprobe = await asyncio.to_thread(
            subprocess.run,
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                stream_url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(ffprobe.returncode, 0, ffprobe.stderr)
        probed = json.loads(ffprobe.stdout)
        audio_stream = next(
            item for item in probed["streams"] if item["codec_type"] == "audio"
        )
        self.assertEqual(audio_stream["codec_name"], "flac")
        self.assertEqual(int(audio_stream["sample_rate"]), 44100)
        self.assertEqual(int(audio_stream["channels"]), 2)
        self.assertEqual(int(audio_stream["bits_per_raw_sample"]), 16)
        self.assertAlmostEqual(float(probed["format"]["duration"]), 4.0, delta=0.1)

        seek = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                "2",
                "-i",
                stream_url,
                "-t",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(seek.returncode, 0, seek.stderr)

        deleted = await self.client.delete(f"/v1/sessions/{session_id}", headers=AUTH)
        self.assertEqual(deleted.status_code, 204)
        gone = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(gone.status_code, 404)
        self.assertEqual((await self.client.get("/v1/sessions", headers=AUTH)).json(), [])

    async def test_04_capacity_concurrency_and_cleanup(self) -> None:
        first, second = await asyncio.gather(self._create_stream(), self._create_stream())
        self.assertNotEqual(first["session_id"], second["session_id"])
        third = await self.client.post(
            "/v1/streams", headers=AUTH, json={"track_id": "mocktrack1"}
        )
        self.assertEqual(third.status_code, 503)
        self.assertEqual(third.json()["error"]["code"], "capacity_exhausted")
        self.assertEqual(third.headers.get("retry-after"), "5")
        sessions = (await self.client.get("/v1/sessions", headers=AUTH)).json()
        self.assertEqual(len(sessions), 2)

        for session in (first, second):
            response = await self.client.delete(
                f"/v1/sessions/{session['session_id']}", headers=AUTH
            )
            self.assertEqual(response.status_code, 204)
        replacement = await self._create_stream()
        self.assertNotIn(replacement["session_id"], {first["session_id"], second["session_id"]})
        await self.client.delete(
            f"/v1/sessions/{replacement['session_id']}", headers=AUTH
        )
        missing = await self.client.delete("/v1/sessions/does-not-exist", headers=AUTH)
        self.assertEqual(missing.status_code, 404)

    async def test_05_invalid_requests_and_download_failure(self) -> None:
        hi_res = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": "mocktrack1", "quality": "hi_res"},
        )
        self.assertEqual(hi_res.status_code, 200, hi_res.text)
        await self.client.delete(
            f"/v1/sessions/{hi_res.json()['session_id']}", headers=AUTH
        )
        no_auth = await self.client.post("/v1/streams", json={"track_id": "mocktrack1"})
        self.assertEqual(no_auth.status_code, 401)
        bad_quality = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": "mocktrack1", "quality": "ultra"},
        )
        self.assertEqual(bad_quality.status_code, 422)
        bad_id = await self.client.post(
            "/v1/streams", headers=AUTH, json={"track_id": "bad!id"}
        )
        self.assertEqual(bad_id.status_code, 422)
        extra_field = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": "mocktrack1", "surprise": True},
        )
        self.assertEqual(extra_field.status_code, 422)
        unknown = await self.client.post(
            "/v1/streams", headers=AUTH, json={"track_id": "unknowntrack"}
        )
        self.assertEqual(unknown.status_code, 502)
        self.assertEqual(unknown.json()["error"]["code"], "download_failed")
        self.assertEqual((await self.client.get("/v1/sessions", headers=AUTH)).json(), [])


class ArchiveEndToEndTests(unittest.IsolatedAsyncioTestCase):
    """Exercise a real container running with storage_mode=archive."""

    async def asyncSetUp(self) -> None:
        self.client = httpx.AsyncClient(base_url=ARCHIVE_URL, timeout=60.0)
        self.addAsyncCleanup(self.client.aclose)
        response = await self.client.get("/v1/sessions", headers=AUTH)
        if response.status_code == 200:
            for session in response.json():
                await self.client.delete(
                    f"/v1/sessions/{session['session_id']}", headers=AUTH
                )
        self.archive_audio = ARCHIVE_ROOT / "archive"
        existing = list(self.archive_audio.rglob("*.flac")) if self.archive_audio.exists() else []
        for path in existing:
            path.unlink()

    async def test_archive_layout_index_and_reuse(self) -> None:
        info = await self.client.get("/v1/info", headers=AUTH)
        self.assertEqual(info.status_code, 200, info.text)
        self.assertEqual(info.json()["storage_mode"], "archive")

        created = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": "mocktrack1", "quality": "lossless"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        session_id = created.json()["session_id"]
        audio = await self.client.get(f"/v1/streams/{session_id}")
        self.assertEqual(audio.status_code, 200)
        self.assertTrue(audio.content.startswith(b"fLaC"))
        deleted = await self.client.delete(
            f"/v1/sessions/{session_id}", headers=AUTH
        )
        self.assertEqual(deleted.status_code, 204)

        files = list(self.archive_audio.rglob("*.flac"))
        self.assertEqual(len(files), 1)
        archived = files[0]
        relative = archived.relative_to(self.archive_audio)
        self.assertEqual(relative.parts[0], "Mock Artist")
        self.assertEqual(relative.parts[1], "Mock Album (2026)")
        self.assertIn("[mocktrack1] [lossless]", archived.name)
        self.assertFalse(list(self.archive_audio.rglob("metadata.json")))
        self.assertFalse(any((ARCHIVE_ROOT / "cache").rglob("*.flac")))
        original_bytes = archived.read_bytes()
        original_mtime = archived.stat().st_mtime_ns

        index_path = ARCHIVE_ROOT / "state" / "archive.sqlite3"
        self.assertTrue(index_path.is_file())
        with sqlite3.connect(f"file:{index_path}?mode=ro", uri=True) as connection:
            row = connection.execute(
                "SELECT relative_path, title, artists, album, status "
                "FROM archive_entries WHERE track_id = ? AND quality = ?",
                ("mocktrack1", "LOSSLESS"),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], relative.as_posix())
        self.assertEqual(row[1], "Test Tone")
        self.assertEqual(row[2], "Mock Artist")
        self.assertEqual(row[3], "Mock Album")
        self.assertEqual(row[4], "ready")

        replay = await self.client.post(
            "/v1/streams",
            headers=AUTH,
            json={"track_id": "mocktrack1", "quality": "lossless"},
        )
        self.assertEqual(replay.status_code, 200, replay.text)
        replay_id = replay.json()["session_id"]
        replay_audio = await self.client.get(f"/v1/streams/{replay_id}")
        self.assertEqual(replay_audio.content, original_bytes)
        self.assertEqual(archived.read_bytes(), original_bytes)
        self.assertEqual(archived.stat().st_mtime_ns, original_mtime)
        await self.client.delete(f"/v1/sessions/{replay_id}", headers=AUTH)
        self.assertEqual(len(list(self.archive_audio.rglob("*.flac"))), 1)
        self.assertTrue(archived.is_file())


class ProgressiveEndToEndTests(unittest.IsolatedAsyncioTestCase):
    """Compare buffered and progressive playback with a throttled provider."""

    async def asyncSetUp(self) -> None:
        self.buffered = httpx.AsyncClient(base_url=BUFFERED_URL, timeout=60.0)
        self.progressive = httpx.AsyncClient(base_url=PROGRESSIVE_URL, timeout=60.0)
        self.addAsyncCleanup(self.buffered.aclose)
        self.addAsyncCleanup(self.progressive.aclose)
        await self._delete_all_sessions(self.buffered)
        await self._delete_all_sessions(self.progressive)

    async def _delete_all_sessions(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/sessions", headers=AUTH)
        if response.status_code == 200:
            for session in response.json():
                await client.delete(
                    f"/v1/sessions/{session['session_id']}", headers=AUTH
                )

    async def _measure_buffered(self) -> tuple[float, float, bytes, str]:
        started = time.perf_counter()
        response = await self.buffered.post(
            "/v1/streams",
            headers=AUTH,
            json={
                "track_id": "mocktrack1",
                "quality": "lossless",
                "services": ["ext:mock-slow"],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        post_elapsed = time.perf_counter() - started
        created = response.json()
        self.assertGreater(created["size_bytes"], 0)
        session_id = created["session_id"]
        first_byte = None
        chunks: list[bytes] = []
        async with self.buffered.stream(
            "GET", f"/v1/streams/{session_id}"
        ) as stream:
            self.assertEqual(stream.status_code, 200)
            async for chunk in stream.aiter_bytes():
                if first_byte is None:
                    first_byte = time.perf_counter() - started
                chunks.append(chunk)
        self.assertIsNotNone(first_byte)
        deleted = await self.buffered.delete(
            f"/v1/sessions/{session_id}", headers=AUTH
        )
        self.assertEqual(deleted.status_code, 204)
        return post_elapsed, first_byte, b"".join(chunks), session_id

    async def _play_ffmpeg(self, url: str) -> tuple[float, int, str]:
        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            url,
            "-t",
            "1",
            "-f",
            "null",
            "-",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await process.communicate()
        return (
            time.perf_counter() - started,
            process.returncode or 0,
            stderr.decode("utf-8", "replace"),
        )

    async def test_progressive_stream_starts_earlier_and_reuses_after_completion(
        self,
    ) -> None:
        buffered_post, buffered_first, expected, _ = await self._measure_buffered()

        started = time.perf_counter()
        response = await self.progressive.post(
            "/v1/streams",
            headers=AUTH,
            json={
                "track_id": "mocktrack1",
                "quality": "lossless",
                "services": ["ext:mock-slow"],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        progressive_post = time.perf_counter() - started
        created = response.json()
        self.assertEqual(created["size_bytes"], 0)
        session_id = created["session_id"]
        ffmpeg_task = asyncio.create_task(self._play_ffmpeg(created["url"]))
        first_byte = None
        chunks: list[bytes] = []
        async with self.progressive.stream(
            "GET", f"/v1/streams/{session_id}"
        ) as stream:
            self.assertEqual(stream.status_code, 200)
            self.assertNotIn("content-length", stream.headers)
            self.assertEqual(stream.headers["accept-ranges"], "none")
            async for chunk in stream.aiter_bytes():
                if first_byte is None:
                    first_byte = time.perf_counter() - started
                chunks.append(chunk)
        self.assertIsNotNone(first_byte)
        ffmpeg_elapsed, ffmpeg_code, ffmpeg_error = await ffmpeg_task
        self.assertEqual(ffmpeg_code, 0, ffmpeg_error)
        playback_elapsed = progressive_post + ffmpeg_elapsed
        content = b"".join(chunks)
        self.assertEqual(content, expected)
        self.assertLess(progressive_post, buffered_post)
        self.assertLess(first_byte, buffered_post)
        print(
            "BENCHMARK slow-download "
            f"buffered_post={buffered_post:.3f}s "
            f"buffered_first_byte={buffered_first:.3f}s "
            f"progressive_post={progressive_post:.3f}s "
            f"progressive_first_byte={first_byte:.3f}s "
            f"progressive_ffmpeg_1s_playback={playback_elapsed:.3f}s",
            flush=True,
        )

        completed_range = await self.progressive.get(
            f"/v1/streams/{session_id}",
            headers={"Range": "bytes=0-999"},
        )
        self.assertEqual(completed_range.status_code, 206)
        self.assertEqual(completed_range.content, expected[:1000])
        self.assertEqual(
            completed_range.headers["content-range"],
            f"bytes 0-999/{len(expected)}",
        )
        deleted = await self.progressive.delete(
            f"/v1/sessions/{session_id}", headers=AUTH
        )
        self.assertEqual(deleted.status_code, 204)


if __name__ == "__main__":
    unittest.main()

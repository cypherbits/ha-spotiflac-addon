"""Download and audio probing backed by the Mornye Python engine."""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings
from .errors import AudioProbeError, DownloadFailedError, DownloadTimeoutError
from .models import AudioFormatOut

LOGGER = logging.getLogger(__name__)

_AUDIO_SUFFIXES = {
    ".flac",
    ".m4a",
    ".mp4",
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".aiff",
    ".aif",
    ".wv",
    ".tta",
    ".ape",
    ".webm",
    ".aac",
}

_CONTENT_TYPE_BY_CODEC = {
    "flac": "flac",
    "alac": "m4a",
    "aac": "m4a",
    "mp3": "mp3",
    "opus": "ogg",
    "vorbis": "ogg",
    "pcm_s16le": "wav",
    "pcm_s24le": "wav",
    "pcm_s32le": "wav",
    "pcm_f32le": "wav",
    "wmav2": "wma",
    "wmapro": "wma",
    "wmalossless": "wma",
    "wavpack": "wavpack",
    "tta": "tta",
    "ape": "ape",
    "eac3": "m4a",
    "ac3": "m4a",
}

_SAMPLE_FMT_BITS = {
    "u8": 8,
    "s16": 16,
    "s32": 32,
    "s64": 64,
    "flt": 32,
    "dbl": 64,
}


@dataclass(frozen=True)
class DownloadOutcome:
    """A finished local download and its probed audio properties."""

    file_path: Path
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int


DownloadFn = Callable[[str, str, tuple[str, ...], Path], Awaitable[tuple[Path, str]]]
ProbeFn = Callable[[Path], Awaitable[tuple[AudioFormatOut, int]]]


class MornyeEngine:
    """Thin adapter around Mornye with injectable seams for tests."""

    def __init__(
        self,
        settings: Settings,
        *,
        download_fn: DownloadFn | None = None,
        probe_fn: ProbeFn | None = None,
    ) -> None:
        self.settings = settings
        self._download_fn = download_fn
        self._probe_fn = probe_fn
        self._download_lock = asyncio.Lock()

    @property
    def mornye_version(self) -> str | None:
        """Return the installed Mornye package version."""
        try:
            return importlib.metadata.version("mornye")
        except importlib.metadata.PackageNotFoundError:
            return None

    async def sync_extensions(self) -> None:
        """Install or update extensions from the configured registry."""
        if not self.settings.sync_extensions:
            return
        try:
            await asyncio.to_thread(self._sync_extensions_sync)
        except Exception as exc:  # noqa: BLE001 - startup must survive registry outages
            LOGGER.warning("Extension synchronization failed: %s", exc)

    @staticmethod
    def _sync_extensions_sync() -> None:
        from mornye.extensions.manager import ExtensionManager

        manager = ExtensionManager(auto_install_downloads=True)
        installed = manager.list_installed()
        LOGGER.info("Mornye extensions available: %s", ", ".join(e.name for e in installed))

    async def list_providers(self) -> list[dict[str, Any]]:
        """Return installed extensions and the provider kinds they expose."""
        try:
            return await asyncio.to_thread(self._list_providers_sync)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Could not enumerate extensions: %s", exc)
            return []

    @staticmethod
    def _list_providers_sync() -> list[dict[str, Any]]:
        from mornye.extensions.manager import ExtensionManager

        manager = ExtensionManager(auto_install_downloads=False)
        providers: list[dict[str, Any]] = []
        for extension in manager.list_installed():
            providers.append(
                {
                    "id": extension.name,
                    "version": getattr(extension, "version", ""),
                    "runtime": extension.runtime,
                    "types": sorted(extension.types),
                    "download_provider": "download_provider" in extension.types,
                    "metadata_provider": "metadata_provider" in extension.types,
                }
            )
        return sorted(providers, key=lambda item: str(item["id"]))

    async def download_track(
        self,
        spotify_url: str,
        quality: str,
        services: tuple[str, ...],
        dest_dir: Path,
    ) -> DownloadOutcome:
        """Download one track into ``dest_dir`` and inspect the result."""
        await asyncio.to_thread(dest_dir.mkdir, parents=True, exist_ok=True)
        try:
            async with asyncio.timeout(self.settings.download_timeout_seconds):
                async with self._download_lock:
                    if self._download_fn is not None:
                        path, provider = await self._download_fn(
                            spotify_url, quality, services, dest_dir
                        )
                    else:
                        try:
                            path, provider = await self._run_mornye(
                                spotify_url, quality, services, dest_dir
                            )
                        except DownloadFailedError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - normalize Mornye failures
                            LOGGER.warning("Mornye download failed: %s", exc)
                            detail = str(exc).strip() or type(exc).__name__
                            raise DownloadFailedError(
                                f"Mornye could not download the track: {detail[:300]}"
                            ) from exc
        except TimeoutError as exc:
            raise DownloadTimeoutError(
                "The download did not finish before the configured timeout"
            ) from exc
        size_bytes = await asyncio.to_thread(_file_size, path)
        if size_bytes is None:
            raise DownloadFailedError("The engine reported success without an audio file")
        audio_format, duration_ms = await self.probe_path(path)
        return DownloadOutcome(
            file_path=path,
            provider=provider,
            audio_format=audio_format,
            duration_ms=duration_ms,
            size_bytes=size_bytes,
        )

    async def probe_path(self, path: Path) -> tuple[AudioFormatOut, int]:
        """Inspect a complete or temporary audio file with ffprobe."""
        probe = self._probe_fn or probe_audio
        try:
            return await probe(path)
        except AudioProbeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AudioProbeError(f"Could not inspect downloaded audio: {exc}") from exc

    async def probe_prefix(
        self, path: Path, max_bytes: int = 256 * 1024
    ) -> tuple[AudioFormatOut, int]:
        """Inspect a stable snapshot of a growing partial audio file."""
        suffix = Path(path.name.removesuffix(".part")).suffix or ".audio"
        snapshot = path.parent / f".probe-{uuid.uuid4().hex}{suffix}"

        def copy_prefix() -> int:
            with path.open("rb") as source, snapshot.open("wb") as target:
                data = source.read(max_bytes)
                target.write(data)
                return len(data)

        try:
            copied = await asyncio.to_thread(copy_prefix)
        except BaseException:
            with suppress(OSError):
                snapshot.unlink()
            raise
        if copied == 0:
            with suppress(OSError):
                snapshot.unlink()
            raise AudioProbeError("The partial audio file is empty")
        try:
            return await self.probe_path(snapshot)
        finally:
            with suppress(OSError):
                snapshot.unlink()

    async def _run_mornye(
        self,
        spotify_url: str,
        quality: str,
        services: tuple[str, ...],
        dest_dir: Path,
    ) -> tuple[Path, str]:
        from mornye import AsyncMornye

        client = AsyncMornye(
            output_dir=str(dest_dir),
            services=list(services),
            quality=quality,
            filename_format="audio",
            embed_lyrics=False,
            save_lrc=False,
            save_canvas=False,
            save_animated_artwork=False,
            enrich_metadata=False,
            sync_extensions=False,
            max_concurrent_downloads=1,
            track_max_retries=0,
            log_level=self.settings.mornye_log_level,
        )
        async with client:
            failed = await client.download_track(spotify_url)
        if failed:
            titles = ", ".join(str(getattr(item, "title", "track")) for item in failed)
            raise DownloadFailedError(
                f"Mornye could not download {titles}; "
                "see the sidecar log for the provider error"
            )
        path = _find_audio_file(dest_dir)
        if path is None:
            raise DownloadFailedError("Mornye returned no audio for the requested track")
        if not _is_inside(path, dest_dir):
            raise DownloadFailedError("The engine wrote outside its session directory")
        provider = _successful_provider(client)
        return path, provider


def _successful_provider(client: Any) -> str:
    """Return the provider that succeeded, if Mornye exposes its results."""
    downloader = getattr(client, "_downloader", None)
    results = getattr(downloader, "_last_results", None)
    if isinstance(results, dict):
        for result in results.values():
            if getattr(result, "success", False):
                provider = str(getattr(result, "provider", "") or "").removeprefix("ext:")
                if provider:
                    return provider
    return "unknown"


def _file_size(path: Path) -> int | None:
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def find_partial_flac_file(root: Path) -> Path | None:
    """Return the single growing FLAC part file, if it is unambiguous."""
    try:
        candidates = [
            item
            for item in root.iterdir()
            if item.is_file()
            and item.name.lower().endswith(".flac.part")
            and ".seg" not in item.name.lower()
            and not item.name.startswith(".")
        ]
    except OSError:
        return None
    return candidates[0] if len(candidates) == 1 else None


def _find_audio_file(root: Path) -> Path | None:
    candidates = [
        item
        for item in root.rglob("*")
        if item.is_file()
        and item.suffix.lower() in _AUDIO_SUFFIXES
        and not item.name.startswith(".")
        and item.stat().st_size > 0
    ]
    return max(candidates, key=lambda item: item.stat().st_size, default=None)


def _parse_number(value: Any) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() == "N/A":
        return None
    match = re.match(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return int(round(float(match.group(0))))


def _bit_depth(stream: dict[str, Any]) -> int | None:
    for key in ("bits_per_raw_sample", "bits_per_sample"):
        parsed = _parse_number(stream.get(key))
        if parsed and parsed > 0:
            return parsed
    sample_fmt = str(stream.get("sample_fmt") or "").lower()
    return _SAMPLE_FMT_BITS.get(sample_fmt)


def normalize_probe(data: dict[str, Any], size_bytes: int) -> tuple[AudioFormatOut, int]:
    """Convert ffprobe JSON into the sidecar's audio format and duration."""
    streams = data.get("streams") or []
    stream = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if stream is None:
        raise AudioProbeError("The downloaded file has no audio stream")
    fmt = data.get("format") or {}
    codec = str(stream.get("codec_name") or "unknown").lower()
    format_names = [name.strip() for name in str(fmt.get("format_name") or "").split(",")]
    container = format_names[0] if format_names and format_names[0] else "unknown"
    content_type = _CONTENT_TYPE_BY_CODEC.get(codec)
    if content_type is None:
        for candidate in ("flac", "mp3", "ogg", "wav", "mp4", "m4a"):
            if candidate in format_names:
                content_type = candidate
                break
    if content_type is None:
        content_type = codec
    duration_s = float(fmt.get("duration") or stream.get("duration") or 0.0)
    bit_rate = _parse_number(stream.get("bit_rate")) or _parse_number(fmt.get("bit_rate"))
    return (
        AudioFormatOut(
            content_type=content_type,
            codec=codec,
            container=container,
            sample_rate=_parse_number(stream.get("sample_rate")),
            bit_depth=_bit_depth(stream),
            channels=_parse_number(stream.get("channels")),
            bit_rate=bit_rate,
        ),
        int(round(duration_s * 1000)),
    )


async def probe_audio(path: Path) -> tuple[AudioFormatOut, int]:
    """Run ffprobe against a downloaded file and normalize the result."""
    try:
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AudioProbeError("ffprobe is not installed in the sidecar image") from exc
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise AudioProbeError("ffprobe timed out") from exc
    if process.returncode != 0:
        detail = stderr.decode("utf-8", "replace").strip()
        raise AudioProbeError(f"ffprobe rejected the downloaded file: {detail[:200]}")
    try:
        data = json.loads(stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise AudioProbeError("ffprobe returned invalid JSON") from exc
    size_bytes = await asyncio.to_thread(os.path.getsize, path)
    return normalize_probe(data, size_bytes)

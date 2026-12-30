"""Deterministic extension registry and media server for integration tests."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import time
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST = "0.0.0.0"
PORT = 8080
BASE_URL = f"http://mock-registry:{PORT}"
TONE_PATH = Path(tempfile.gettempdir()) / "spotiflacd-test-tone.flac"
SLOW_CHUNK_BYTES = 4096
SLOW_DELAY_SECONDS = 0.1


def _zip_directory(directory: Path) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(directory).as_posix())
    return buffer.getvalue()


def _generate_tone() -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "flac",
            "-metadata",
            "title=Test Tone",
            "-metadata",
            "artist=Mock Artist",
            "-metadata",
            "album=Mock Album",
            "-y",
            str(TONE_PATH),
        ],
        check=True,
    )


def _build_utilities_package() -> tuple[bytes, str]:
    """Overlay deterministic metadata on the upstream utilities runtime.

    The signed-session, solver, and Tidal helper modules come unchanged from
    the upstream utilities archive. Only the Spotify metadata client is
    replaced with the in-memory fixture client.
    """
    source = zipfile.ZipFile(ROOT / "utilities_upstream.sflx")
    manifest = json.loads(source.read("manifest.json"))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            if info.filename == "spotify_metadata.py":
                continue
            target.writestr(info, source.read(info.filename))
        target.writestr(
            "spotify_metadata.py", (ROOT / "utilities" / "spotify_metadata.py").read_bytes()
        )
    return output.getvalue(), str(manifest.get("version") or "1.0.0")


def _build_assets() -> dict[str, bytes]:
    _generate_tone()
    mock_package = _zip_directory(ROOT / "extension")
    slow_package = _zip_directory(ROOT / "slow_extension")
    utilities_package, utilities_version = _build_utilities_package()
    registry = {
        "version": 1,
        "updated_at": "2026-12-22T00:00:00Z",
        "extensions": [
            {
                "id": "utilities",
                "name": "utilities",
                "display_name": "Test Utilities",
                "version": utilities_version,
                "description": "Deterministic metadata utilities for integration tests.",
                "download_url": f"{BASE_URL}/utilities.sflx",
                "sha256": hashlib.sha256(utilities_package).hexdigest(),
                "category": "utility",
                "tags": ["python", "test"],
                "min_app_version": "1.0.0",
                "runtime": "python",
            },
            {
                "id": "mock",
                "name": "mock",
                "display_name": "Mock Provider",
                "version": "0.1.0",
                "description": "Deterministic local test provider.",
                "download_url": f"{BASE_URL}/mock.sflx",
                "sha256": hashlib.sha256(mock_package).hexdigest(),
                "category": "download",
                "tags": ["test", "download"],
                "min_app_version": "1.0.0",
            },
            {
                "id": "mock-slow",
                "name": "mock-slow",
                "display_name": "Mock Slow Provider",
                "version": "0.1.0",
                "description": "Throttled local test provider.",
                "download_url": f"{BASE_URL}/mock-slow.sflx",
                "sha256": hashlib.sha256(slow_package).hexdigest(),
                "category": "download",
                "tags": ["test", "download"],
                "min_app_version": "1.0.0",
            },
        ],
    }
    return {
        "/registry.json": json.dumps(registry, indent=2).encode("utf-8"),
        "/mock.sflx": mock_package,
        "/mock-slow.sflx": slow_package,
        "/utilities.sflx": utilities_package,
        "/tone.flac": TONE_PATH.read_bytes(),
        "/healthz": b'{"status":"ok"}',
    }


ASSETS = _build_assets()


class Handler(BaseHTTPRequestHandler):
    """Serve the prebuilt registry, extension archives, and test FLAC."""

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/slow-tone.flac":
            self._serve_slow_tone()
            return
        payload = ASSETS.get(path)
        if payload is None:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return
        content_type = "application/octet-stream"
        if self.path.startswith("/registry.json") or self.path.startswith("/healthz"):
            content_type = "application/json"
        elif self.path.startswith("/tone.flac"):
            content_type = "audio/flac"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_slow_tone(self) -> None:
        payload = TONE_PATH.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "audio/flac")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            for offset in range(0, len(payload), SLOW_CHUNK_BYTES):
                self.wfile.write(payload[offset : offset + SLOW_CHUNK_BYTES])
                self.wfile.flush()
                time.sleep(SLOW_DELAY_SECONDS)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write("[mock-registry] " + (format % args) + "\n")


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"mock registry listening on {BASE_URL}", flush=True)
    server.serve_forever()

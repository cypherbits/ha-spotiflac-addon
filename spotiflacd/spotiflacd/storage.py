"""Shared models for persisted audio storage."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .models import AudioFormatOut


@dataclass(frozen=True)
class StoredEntry:
    """Audio stored by the sidecar and the metadata needed to serve it."""

    file_path: Path
    provider: str
    audio_format: AudioFormatOut
    duration_ms: int
    size_bytes: int

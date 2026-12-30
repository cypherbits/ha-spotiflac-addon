#!/usr/bin/env python3
"""Validate metadata and run the complete Docker-based test suite."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", "compose.test.yaml"]


def run(label: str, args: list[str], *, check: bool = True) -> int:
    print(f"\n==> {label}", flush=True)
    completed = subprocess.run(args, cwd=ROOT, check=False)
    if check and completed.returncode != 0:
        raise SystemExit(f"{label} failed with exit code {completed.returncode}")
    return completed.returncode


def compose(label: str, args: list[str], *, check: bool = True) -> int:
    return run(label, [*COMPOSE, *args], check=check)


def main() -> int:
    skip_build = "--skip-build" in sys.argv[1:]
    run(
        "Validate add-on and release metadata",
        [sys.executable, str(ROOT / "scripts" / "validate_release.py")],
    )
    try:
        compose("Clean previous test containers", ["down", "-v", "--remove-orphans"], check=False)
        if not skip_build:
            compose("Build test images", ["build"])
        compose(
            "Start mock registry and sidecars",
            [
                "up",
                "-d",
                "mock-registry",
                "sidecar",
                "sidecar-archive",
                "sidecar-buffered",
                "sidecar-progressive",
            ],
        )
        compose("Sidecar unit tests", ["run", "--rm", "--no-deps", "sidecar-unit"])
        compose("Entrypoint root-only options test", ["run", "--rm", "--no-deps", "entrypoint-test"])
        compose("Sidecar end-to-end tests", ["run", "--rm", "--no-deps", "e2e"])
    finally:
        compose("Stop and remove test containers", ["down", "-v", "--remove-orphans"], check=False)
    print("\nAll test suites passed.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

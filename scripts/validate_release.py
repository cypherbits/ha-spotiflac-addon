#!/usr/bin/env python3
"""Validate release versions and Home Assistant add-on metadata."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = ROOT / "spotiflacd"
CONFIG_PATH = ADDON_DIR / "config.yaml"
COMPOSE_PATH = ROOT / "compose.yaml"
PACKAGE_INIT = ADDON_DIR / "spotiflacd" / "__init__.py"
EXPECTED_IMAGE = "ghcr.io/cypherbits/ha-spotiflac-addon"
REQUIRED_CONFIG_KEYS = {
    "name",
    "version",
    "slug",
    "description",
    "arch",
    "image",
    "ports",
    "options",
    "schema",
}


def _package_version() -> str:
    text = PACKAGE_INIT.read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    if not match:
        raise SystemExit("__version__ was not found in spotiflacd/__init__.py")
    return match.group(1)


def main() -> int:
    errors: list[str] = []
    if not (ROOT / "repository.yaml").is_file():
        errors.append("repository.yaml is missing")
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        errors.append("config.yaml must contain a mapping")
        config = {}

    for key in sorted(REQUIRED_CONFIG_KEYS - set(config)):
        errors.append(f"config.yaml is missing required key: {key}")
    if config.get("image") != EXPECTED_IMAGE:
        errors.append(f"config.yaml image must be {EXPECTED_IMAGE!r}")
    if config.get("slug") != "spotiflacd":
        errors.append("config.yaml slug must be 'spotiflacd'")
    if sorted(config.get("arch") or []) != ["aarch64", "amd64"]:
        errors.append("config.yaml arch must list aarch64 and amd64")
    if config.get("ports", {}).get("8765/tcp") != 8765:
        errors.append("config.yaml must publish 8765/tcp to 8765")

    options = config.get("options") or {}
    schema = config.get("schema") or {}
    if not isinstance(options, dict) or not isinstance(schema, dict):
        errors.append("config.yaml options and schema must be mappings")
    else:
        missing_schema = sorted(set(options) - set(schema))
        missing_options = sorted(set(schema) - set(options))
        if missing_schema:
            errors.append(f"options without schema entries: {missing_schema}")
        if missing_options:
            errors.append(f"schema entries without options defaults: {missing_options}")

    try:
        compose = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    except OSError as exc:
        errors.append(f"compose.yaml could not be read: {exc}")
        compose = {}
    services = compose.get("services") if isinstance(compose, dict) else {}
    service = services.get("spotiflacd") if isinstance(services, dict) else None
    if not isinstance(service, dict):
        errors.append("compose.yaml must define the spotiflacd service")
    else:
        environment = service.get("environment") or {}
        if environment.get("SPOTIFLACD_CONFIG_SOURCE") != "env":
            errors.append("compose spotiflacd must force SPOTIFLACD_CONFIG_SOURCE=env")
        mode = str(environment.get("SPOTIFLACD_STORAGE_MODE", ""))
        if ":-archive" not in mode:
            errors.append("compose spotiflacd must default to archive storage mode")
        progressive = str(environment.get("SPOTIFLACD_PROGRESSIVE_STREAMING", ""))
        if ":-false" not in progressive:
            errors.append(
                "compose spotiflacd must keep progressive streaming off by default"
            )
        volumes = service.get("volumes") or []
        if not any(
            isinstance(item, str) and item.endswith(":/data")
            for item in volumes
        ):
            errors.append("compose spotiflacd must bind a host folder at /data")
        if "volumes" in compose:
            errors.append("compose.yaml must not declare a named /data volume")

    version = str(config.get("version", ""))
    package_version = _package_version()
    if version != package_version:
        errors.append(
            f"config.yaml version {version!r} does not match package version "
            f"{package_version!r}"
        )
    changelog = (ADDON_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    if f"## {version}" not in changelog:
        errors.append(f"CHANGELOG.md has no section for {version}")

    tag = ""
    for arg in sys.argv[1:]:
        if arg.startswith("--tag="):
            tag = arg.split("=", 1)[1]
    if not tag and __import__("os").environ.get("GITHUB_REF_TYPE") == "tag":
        tag = __import__("os").environ.get("GITHUB_REF_NAME", "")
    if tag:
        normalized = tag.removeprefix("v")
        if normalized != version:
            errors.append(
                f"release tag {tag!r} does not match add-on version {version!r}"
            )

    if errors:
        print("Release validation failed:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"Release validation passed: version {version}, tag {tag or 'not set'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

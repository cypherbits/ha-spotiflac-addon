"""Container entry point for spotiflacd in Home Assistant and generic Docker."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_OPTIONS_FILE = Path("/data/options.json")

OPTION_ENV_MAP = {
    "token": "SPOTIFLACD_TOKEN",
    "services": "SPOTIFLACD_SERVICES",
    "session_ttl_seconds": "SPOTIFLACD_SESSION_TTL_SECONDS",
    "max_sessions": "SPOTIFLACD_MAX_SESSIONS",
    "max_wait_seconds": "SPOTIFLACD_MAX_WAIT_SECONDS",
    "download_timeout_seconds": "SPOTIFLACD_DOWNLOAD_TIMEOUT_SECONDS",
    "cleanup_interval_seconds": "SPOTIFLACD_CLEANUP_INTERVAL_SECONDS",
    "log_level": "SPOTIFLACD_MORNYE_LOG_LEVEL",
    "cache_enabled": "SPOTIFLACD_CACHE_ENABLED",
    "cache_ttl_days": "SPOTIFLACD_CACHE_TTL_DAYS",
    "cache_max_gb": "SPOTIFLACD_CACHE_MAX_GB",
    "progressive_streaming": "SPOTIFLACD_PROGRESSIVE_STREAMING",
    "sync_extensions": "SPOTIFLACD_SYNC_EXTENSIONS",
    "lossless_quality": "SPOTIFLACD_LOSSLESS_QUALITY",
    "hi_res_quality": "SPOTIFLACD_HI_RES_QUALITY",
    "public_url": "SPOTIFLACD_PUBLIC_URL",
    "registry": "MORNYE_REGISTRIES",
    "extension_update_interval": "MORNYE_EXT_UPDATE_INTERVAL",
    "allow_private_network": "MORNYE_EXT_ALLOW_PRIVATE_NETWORK",
}

BOOLEAN_OPTIONS = {
    "sync_extensions",
    "allow_private_network",
    "cache_enabled",
    "progressive_streaming",
}


def _option_value(key: str, value: object) -> str:
    """Convert one Home Assistant option value to an environment string."""
    if key in BOOLEAN_OPTIONS:
        if isinstance(value, bool):
            enabled = value
        else:
            text = str(value).strip().lower()
            enabled = text in {"1", "true", "yes", "on"}
        if key == "allow_private_network":
            return "1" if enabled else "0"
        return "true" if enabled else "false"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value).strip()


def apply_options(options: dict[str, object], environ: dict[str, str]) -> None:
    """Copy supported add-on options into the process environment."""
    for key, env_name in OPTION_ENV_MAP.items():
        if key not in options or options[key] is None:
            continue
        environ[env_name] = _option_value(key, options[key])


def load_options(path: Path) -> dict[str, object]:
    """Read a Home Assistant add-on options file, if it exists."""
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Options file {path} must contain a JSON object")
    return data


def _uses_addon_options(options_path: Path) -> bool | None:
    source = os.getenv("SPOTIFLACD_CONFIG_SOURCE", "auto").strip().lower() or "auto"
    if source == "env":
        return False
    if source == "addon":
        return True if options_path.is_file() else None
    if source != "auto":
        return None
    return options_path.is_file()


def main() -> int:
    """Apply options, validate the token, and exec uvicorn."""
    options_path = Path(
        os.getenv("SPOTIFLACD_OPTIONS_FILE", str(DEFAULT_OPTIONS_FILE))
    )
    addon_options = _uses_addon_options(options_path)
    if addon_options is None:
        print(
            "SPOTIFLACD_CONFIG_SOURCE must be auto, addon, or env; "
            "addon mode also requires the options file.",
            file=sys.stderr,
        )
        return 1
    using_addon_options = addon_options
    if using_addon_options:
        apply_options(load_options(options_path), os.environ)
        # Home Assistant installs always use the bounded track cache.
        os.environ["SPOTIFLACD_STORAGE_MODE"] = "cache"

    token = os.getenv("SPOTIFLACD_TOKEN", "").strip()
    if not token:
        print(
            "SPOTIFLACD_TOKEN is required. Set it in the add-on options or "
            "container environment.",
            file=sys.stderr,
        )
        return 1

    public_url = os.getenv("SPOTIFLACD_PUBLIC_URL", "").strip()
    if using_addon_options and not public_url:
        print(
            "public_url is required in the add-on options. Use the LAN URL "
            "of Home Assistant, for example http://192.168.1.100:8765.",
            file=sys.stderr,
        )
        return 1
    if public_url:
        parsed = urlparse(public_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.path not in {"", "/"}
            or parsed.params
            or parsed.query
            or parsed.fragment
        ):
            print(
                "SPOTIFLACD_PUBLIC_URL/public_url must be a base http(s) URL "
                "without path, query, or fragment.",
                file=sys.stderr,
            )
            return 1

    host = os.getenv("SPOTIFLACD_HOST", "0.0.0.0").strip() or "0.0.0.0"
    try:
        port = int(os.getenv("SPOTIFLACD_PORT", "8765"))
    except ValueError:
        print("SPOTIFLACD_PORT must be an integer", file=sys.stderr)
        return 1
    if not 1 <= port <= 65535:
        print("SPOTIFLACD_PORT must be between 1 and 65535", file=sys.stderr)
        return 1

    mode = "Home Assistant options" if using_addon_options else "environment"
    print(f"Starting spotiflacd on {host}:{port} using {mode}", flush=True)
    argv = [
        sys.executable,
        "-m",
        "uvicorn",
        "spotiflacd.main:create_app",
        "--factory",
        "--host",
        host,
        "--port",
        str(port),
    ]
    os.execv(sys.executable, argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

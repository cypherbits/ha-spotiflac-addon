"""Unit tests for the shared Home Assistant / Docker entry point."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RUN_PATH = Path(__file__).resolve().parents[1] / "run.py"
SPEC = importlib.util.spec_from_file_location("spotiflacd_run", RUN_PATH)
assert SPEC is not None and SPEC.loader is not None
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)


class RunEntrypointTests(unittest.TestCase):
    """Verify option mapping and uvicorn launch behavior."""

    def test_apply_options_maps_ha_options_to_environment(self) -> None:
        environ: dict[str, str] = {}
        run.apply_options(
            {
                "token": "secret",
                "services": "ext:mock,ext:qobuz-web",
                "session_ttl_seconds": 120,
                "log_level": "info",
                "cache_enabled": True,
                "cache_ttl_days": 7,
                "cache_max_gb": 5.5,
                "progressive_streaming": True,
                "sync_extensions": False,
                "allow_private_network": True,
                "public_url": "",
                "registry": "http://registry.test/registry.json",
            },
            environ,
        )
        self.assertEqual(environ["SPOTIFLACD_TOKEN"], "secret")
        self.assertEqual(environ["SPOTIFLACD_SERVICES"], "ext:mock,ext:qobuz-web")
        self.assertEqual(environ["SPOTIFLACD_SESSION_TTL_SECONDS"], "120")
        self.assertEqual(environ["SPOTIFLACD_MORNYE_LOG_LEVEL"], "info")
        self.assertEqual(environ["SPOTIFLACD_CACHE_ENABLED"], "true")
        self.assertEqual(environ["SPOTIFLACD_CACHE_TTL_DAYS"], "7")
        self.assertEqual(environ["SPOTIFLACD_CACHE_MAX_GB"], "5.5")
        self.assertEqual(environ["SPOTIFLACD_PROGRESSIVE_STREAMING"], "true")
        self.assertEqual(environ["SPOTIFLACD_SYNC_EXTENSIONS"], "false")
        self.assertEqual(environ["MORNYE_EXT_ALLOW_PRIVATE_NETWORK"], "1")
        self.assertEqual(environ["SPOTIFLACD_PUBLIC_URL"], "")
        self.assertEqual(
            environ["MORNYE_REGISTRIES"], "http://registry.test/registry.json"
        )
        self.assertNotIn("SPOTIFLACD_MAX_SESSIONS", environ)

    def test_load_options_handles_missing_and_invalid_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run.load_options(root / "missing.json"), {})
            invalid = root / "invalid.json"
            invalid.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                run.load_options(invalid)

    def test_main_requires_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(Path(tmp) / "missing.json"),
                "SPOTIFLACD_TOKEN": "",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()

    def test_main_rejects_invalid_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(Path(tmp) / "missing.json"),
                "SPOTIFLACD_TOKEN": "secret",
                "SPOTIFLACD_PORT": "not-a-port",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()

    def test_main_launches_uvicorn_from_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(Path(tmp) / "missing.json"),
                "SPOTIFLACD_TOKEN": "secret",
                "SPOTIFLACD_HOST": "127.0.0.1",
                "SPOTIFLACD_PORT": "9876",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 0)
                execv.assert_called_once()
                argv = execv.call_args.args[1]
                self.assertEqual(argv[0], run.sys.executable)
                self.assertIn("spotiflacd.main:create_app", argv)
                self.assertIn("127.0.0.1", argv)
                self.assertIn("9876", argv)

    def test_addon_options_require_public_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text(json.dumps({"token": "secret"}), encoding="utf-8")
            env = {"SPOTIFLACD_OPTIONS_FILE": str(options)}
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()

    def test_public_url_must_be_http_or_https(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text(
                json.dumps({"token": "secret", "public_url": "192.168.1.100:8765"}),
                encoding="utf-8",
            )
            env = {"SPOTIFLACD_OPTIONS_FILE": str(options)}
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()

    def test_public_url_cannot_include_path_or_query(self) -> None:
        for value in (
            "http://192.168.1.100:8765/api",
            "http://192.168.1.100:8765/?x=1",
            "http://192.168.1.100:8765/#frag",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                options = Path(tmp) / "options.json"
                options.write_text(
                    json.dumps({"token": "secret", "public_url": value}),
                    encoding="utf-8",
                )
                env = {"SPOTIFLACD_OPTIONS_FILE": str(options)}
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch("sys.stderr"),
                    patch.object(run.os, "execv") as execv,
                ):
                    self.assertEqual(run.main(), 1, value)
                    execv.assert_not_called()

    def test_main_uses_home_assistant_options_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text(
                json.dumps(
                    {
                        "token": "from-options",
                        "public_url": "http://192.168.1.100:8765",
                        "max_sessions": 3,
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(options),
                "SPOTIFLACD_TOKEN": "",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 0)
                self.assertEqual(os.environ["SPOTIFLACD_TOKEN"], "from-options")
                self.assertEqual(os.environ["SPOTIFLACD_MAX_SESSIONS"], "3")
                self.assertEqual(os.environ["SPOTIFLACD_STORAGE_MODE"], "cache")
                execv.assert_called_once()

    def test_addon_mode_forces_cache_even_if_environment_says_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text(
                json.dumps(
                    {
                        "token": "from-options",
                        "public_url": "http://192.168.1.100:8765",
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(options),
                "SPOTIFLACD_STORAGE_MODE": "archive",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 0)
                self.assertEqual(os.environ["SPOTIFLACD_STORAGE_MODE"], "cache")
                execv.assert_called_once()

    def test_environment_source_ignores_restored_addon_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text(
                json.dumps(
                    {
                        "token": "stale-options-token",
                        "max_sessions": 1,
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(options),
                "SPOTIFLACD_CONFIG_SOURCE": "env",
                "SPOTIFLACD_TOKEN": "compose-token",
                "SPOTIFLACD_STORAGE_MODE": "archive",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 0)
                self.assertEqual(os.environ["SPOTIFLACD_TOKEN"], "compose-token")
                self.assertEqual(os.environ["SPOTIFLACD_STORAGE_MODE"], "archive")
                self.assertNotIn("SPOTIFLACD_MAX_SESSIONS", os.environ)
                execv.assert_called_once()

    def test_invalid_config_source_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(Path(tmp) / "missing.json"),
                "SPOTIFLACD_CONFIG_SOURCE": "bogus",
                "SPOTIFLACD_TOKEN": "secret",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()

    def test_explicit_addon_source_requires_options_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "SPOTIFLACD_OPTIONS_FILE": str(Path(tmp) / "missing.json"),
                "SPOTIFLACD_CONFIG_SOURCE": "addon",
                "SPOTIFLACD_TOKEN": "secret",
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch("sys.stderr"),
                patch.object(run.os, "execv") as execv,
            ):
                self.assertEqual(run.main(), 1)
                execv.assert_not_called()


if __name__ == "__main__":
    unittest.main()

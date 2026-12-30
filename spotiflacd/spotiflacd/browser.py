"""Compatibility patches for Mornye's browser-based verification solver."""

from __future__ import annotations

import logging
from typing import Any

LOGGER = logging.getLogger(__name__)

WEBGL_FLAG = "--enable-unsafe-swiftshader"
_PATCH_MARKER = "_spotiflacd_webgl_patch"


def _has_flag(options: Any) -> bool:
    arguments = getattr(options, "arguments", ())
    return WEBGL_FLAG in arguments


def patch_solver_options(solver: Any) -> bool:
    """Make the solver enable software WebGL when no GPU is available.

    Chrome 145 leaves WebGL unavailable in GPU-less containers unless software
    rendering is explicitly enabled. CloakBrowser already ships SwiftShader
    and can present a desktop-like WebGL renderer once the flag is present.
    The wrapper is idempotent and leaves the original solver module untouched.
    """
    original = getattr(solver, "build_chromium_options", None)
    if not callable(original):
        return False
    if getattr(original, _PATCH_MARKER, False):
        return True

    def build_chromium_options(*args: Any, **kwargs: Any) -> Any:
        options, profile_dir = original(*args, **kwargs)
        if not _has_flag(options):
            options.add_argument(WEBGL_FLAG)
        return options, profile_dir

    setattr(build_chromium_options, _PATCH_MARKER, True)
    solver.build_chromium_options = build_chromium_options
    return True


def ensure_solver_webgl() -> bool:
    """Apply the WebGL patch to the installed Mornye utilities solver."""
    try:
        from mornye.extensions.manager import ExtensionManager

        manager = ExtensionManager(auto_install_downloads=False)
        if manager.get_installed("utilities") is None:
            LOGGER.debug("Mornye utilities is not installed; browser patch skipped")
            return False

        from mornye.extensions import utilities

        solver = utilities.load_module("solver")
    except Exception as exc:  # noqa: BLE001 - optional compatibility patch
        LOGGER.debug("Could not load Mornye browser solver for patching: %s", exc)
        return False

    if not patch_solver_options(solver):
        LOGGER.debug("Mornye solver has no build_chromium_options to patch")
        return False
    LOGGER.debug("Enabled software WebGL for Mornye browser verification")
    return True

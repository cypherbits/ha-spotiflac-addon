"""Unit tests for the Mornye browser solver compatibility patch."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from spotiflacd.browser import WEBGL_FLAG, patch_solver_options


class FakeOptions:
    """Minimal ChromiumOptions double."""

    def __init__(self, arguments: list[str] | None = None) -> None:
        self.arguments = list(arguments or [])

    def add_argument(self, argument: str) -> None:
        self.arguments.append(argument)


class BrowserPatchTests(unittest.TestCase):
    """Verify the solver wrapper adds WebGL exactly once."""

    def test_adds_webgl_flag_and_preserves_result(self) -> None:
        options = FakeOptions(["--no-sandbox"])
        solver = SimpleNamespace(
            build_chromium_options=lambda **kwargs: (options, "/tmp/profile")
        )

        self.assertTrue(patch_solver_options(solver))
        patched_options, profile = solver.build_chromium_options(hidden=True)

        self.assertIs(patched_options, options)
        self.assertEqual(profile, "/tmp/profile")
        self.assertEqual(
            patched_options.arguments, ["--no-sandbox", WEBGL_FLAG]
        )

    def test_patch_is_idempotent(self) -> None:
        options = FakeOptions()
        calls = 0

        def build(**kwargs):
            nonlocal calls
            calls += 1
            return options, "/tmp/profile"

        solver = SimpleNamespace(build_chromium_options=build)

        self.assertTrue(patch_solver_options(solver))
        self.assertTrue(patch_solver_options(solver))
        solver.build_chromium_options(hidden=True)
        solver.build_chromium_options(hidden=False)

        self.assertEqual(calls, 2)
        self.assertEqual(options.arguments.count(WEBGL_FLAG), 1)

    def test_existing_flag_is_not_duplicated(self) -> None:
        options = FakeOptions([WEBGL_FLAG])
        solver = SimpleNamespace(
            build_chromium_options=lambda **kwargs: (options, "/tmp/profile")
        )

        patch_solver_options(solver)
        solver.build_chromium_options()

        self.assertEqual(options.arguments, [WEBGL_FLAG])

    def test_missing_builder_is_ignored(self) -> None:
        self.assertFalse(patch_solver_options(SimpleNamespace()))


if __name__ == "__main__":
    unittest.main()

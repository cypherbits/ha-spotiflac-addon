# Mock registry test fixture

This directory is used only by `compose.test.yaml`.

`server.py` runs a local registry on `http://mock-registry:8080` and serves:

- `registry.json` with a synthetic `mock` download extension and a test
  `utilities` package;
- `mock.sflx`, built from `extension/`;
- `utilities.sflx`, built from `utilities_upstream.sflx` with
  `utilities/spotify_metadata.py` overlaid;
- `tone.flac`, generated at startup with FFmpeg (4 seconds, 44.1 kHz, stereo).

`utilities_upstream.sflx` is the upstream Mornye utilities package version
1.1.8 from `mornyeapp/Mornye-Extension`, used under LGPL-3.0-only and its
accompanying third-party notices. Keeping the upstream runtime gives the test
the real signed-session and helper modules while the overlaid
`spotify_metadata.py` keeps metadata lookups deterministic and offline.

The mock download extension copies `tone.flac` into Mornye's output path using
the normal extension API (`file.download`) and returns metadata matching the
synthetic catalog track. No external service is contacted by these fixtures.

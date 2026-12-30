# Verification record

Date: 2026-12-30

## Release metadata validation

Command:

```bash
python scripts/validate_release.py
```

Result:

```text
Release validation passed: version 0.5.0, tag not set
```

The validator checks `repository.yaml`, the add-on `config.yaml` required
fields, the GHCR image name, slug, architectures, port mapping, option/schema
parity, package version, changelog section, optional release tag match, and
the Compose defaults (environment config source, archive mode, progressive
streaming off, host bind mount, and no named `/data` volume).

## Automated Docker suite

Command:

```bash
python scripts/run_tests.py
```

Result:

```text
==> Validate add-on and release metadata
Release validation passed: version 0.5.0, tag not set
==> Clean previous test containers
==> Build test images
==> Start mock registry and sidecars
==> Sidecar unit tests
Ran 82 tests in 1.316s
OK
==> Entrypoint root-only options test
Entrypoint read root-only options and started successfully.
==> Sidecar end-to-end tests
BENCHMARK slow-download buffered_post=1.704s buffered_first_byte=1.705s progressive_post=0.454s progressive_first_byte=0.463s
Ran 7 tests in 4.518s
OK
==> Stop and remove test containers
All test suites passed.
```

The suite runs against Mornye 2.4.7, pinned as:

```text
ghcr.io/mornyeapp/mornye-python:2.4.7@sha256:da3c3d0975bdd59f3bf69dd787e7dc310111527b4a1a2c38be164345970f515b
```

The cache container uses the shared entrypoint and a mounted
`/data/options.json`, matching the Home Assistant add-on path. A second
container uses environment-only configuration with `storage_mode=archive`
and a separate data volume. The tests cover authentication, metadata
endpoints, Range/HEAD, capacity, expiry, cancellation cleanup, stale-directory
cleanup, ffprobe normalization, option mapping, config-source selection,
environment mode, token validation, log level parsing and validation,
root-only options handling, browser solver patch idempotency, persistent cache
reuse, quality-specific cache keys, corrupt-cache recovery, TTL and
least-recently-used size eviction, archive paths and SQLite index, archive
quarantine and recovery, real Mornye extension installation, real download,
`ffprobe`, `ffmpeg -ss` seeking, and HTTP ranges.

## Progressive streaming (0.5.0)

Opt-in progressive streaming is disabled by default. Tests verify:

- with the option off, slow downloads keep the unchanged buffered flow;
- a growing `audio.flac.part` is probed from a stable prefix snapshot and the
  session is returned before the download completes;
- M4A partials, segmented parts, and failed prefix probes fall back to the
  buffered path;
- cache and archive persistence still runs after completion, and an already
  open file handle keeps reading after the archive move;
- HTTP `GET`/`Range: bytes=0-...` streams before completion without
  `Content-Length`; non-zero `Range`, suffix ranges, and `HEAD` wait for the
  complete file and then use normal seekable responses;
- errors after progressive startup return `download_failed`, delete/close
  cancel background downloads, release slots/locks, and remove temp folders;
- concurrent requests for the same track reuse one download, and a downloading
  session does not expire;
- a throttled real Mornye download on a fresh buffered container and a fresh
  progressive container measures time to first byte in the end-to-end test.

## Archive storage mode (0.4.0)

Version `0.4.0` adds `SPOTIFLACD_STORAGE_MODE=archive`. Docker Compose selects
it by default and mounts `${SPOTIFLACD_DATA_PATH:-./spotiflac-data}` at
`/data`; the Home Assistant add-on always forces `cache` mode. Tests verify:

- readable `Artist/Album (Year)/Track [id] [quality].flac` paths, including
  multidisc albums, sanitized names, quality variants, and fallback names;
- the SQLite index lives under `/data/state` and stores relative paths plus
  display metadata, without `metadata.json` files inside the archive;
- replay and restart reuse the archived file without downloading it again;
- TTL and size cleanup never remove archive entries;
- corrupt files are quarantined instead of deleted before a replacement;
- missing files keep their index rows and existing orphan files are never
  overwritten;
- pending writes recover after a simulated crash, and moving the archive root
  does not break relative index paths;
- the real archive container produces the readable tree and index, and a
  replay leaves the archived file bytes and modification time unchanged;
- Home Assistant options force cache mode, while Compose's environment source
  ignores a restored add-on `options.json`.

## Sidecar API additions (0.3.3)

Version `0.3.3` adds session activity visibility and multi-artist metadata:

- `GET /v1/sessions` reports `active_streams` for each session;
- `DELETE /v1/sessions/{session_id}` returns `409 session_busy` while audio is
  streaming unless `force=true` is passed;
- track and album payloads include `artist_names` lists alongside the existing
  joined `artists` string.

Tests verify busy-delete rejection, forced deletion, active stream reporting,
and artist name propagation for tracks, albums, and artist album listings.

## Session lifecycle hardening (0.3.2)

Version `0.3.2` fixes session capacity and expiry issues found while debugging
playback failures. Tests verify:

- a request waiting for a slot is unblocked when a session expires during the
  wait, without relying on the periodic cleanup loop;
- serving a session refreshes its idle TTL;
- an in-flight audio response is protected from expiry and cleanup;
- a cancelled slot wait does not consume capacity;
- capacity exhaustion logs the active session details.

## Cache hardening (0.3.1)

Version `0.3.1` fixes issues found in the initial cache implementation. Tests
verify:

- cache cleanup skips files referenced by active sessions;
- concurrent requests for the same track and quality download only once;
- dot-only or malformed cache keys cannot escape the cache root;
- lossy fallback results are not cached for lossless/Hi-Res requests;
- the reported provider comes from the successful Mornye result, not the first
  configured service;
- `public_url` rejects paths, queries, and fragments.

## Persistent cache

Version `0.3.0` stores completed downloads under `/data/cache` by track id and
quality tier. A second session for the same track and quality reuses the
cached file without invoking the download engine. Deleting a session removes
only temporary session data and keeps the cached file. Tests verify:

- second play uses the cached file and does not download again;
- lossless and Hi-Res entries are stored separately;
- deleting a corrupt cache file triggers a fresh download;
- disabling the cache removes temporary session files as before;
- entries older than the TTL are removed;
- exceeding the size limit removes least-recently-used entries first.

## Browser WebGL compatibility patch

Local fingerprint testing showed that the Mornye solver launched Chromium 145
in a GPU-less container with WebGL unavailable (`null`). A controlled A/B test
against the real `zarz-v2` challenge produced:

- without the flag: `Turnstile token not obtained after 3 attempts`;
- with `--enable-unsafe-swiftshader`: verification succeeded on the first click.

Version `0.2.2` wraps `utilities.solver.build_chromium_options()` at sidecar
startup to add that flag when missing. The patch is applied in memory, does not
edit the installed extension, is idempotent, and skips cleanly if `utilities`
is unavailable.

## Home Assistant root-only options regression

Home Assistant writes `/data/options.json` as root with restricted
permissions. Version `0.1.1` changed `docker-entrypoint.sh` to copy the options
file to a private runtime file owned by the unprivileged sidecar user before
dropping privileges.

The `entrypoint-test` service creates `/data/options.json` with
`root:root` and mode `0600`, starts the real entrypoint, and verifies that
`/healthz` responds.

## Required add-on Public URL

Version `0.2.4` places `public_url` directly below the sidecar token in the
add-on configuration and requires it when running from Home Assistant options.
The value must be a non-empty `http://` or `https://` URL. Generic Docker
deployments may still omit `SPOTIFLACD_PUBLIC_URL`.

## Service order and session logging

Version `0.2.3` moves Deezer ahead of Amazon and Apple Music in the default
service order. Sidecar lifecycle logs show provider, codec, duration, and size
when a session becomes ready and when it closes.

## Generic Docker smoke test

The same image is built and started through `compose.yaml` with environment
configuration. The Mornye runtime version is verified through `/v1/info` as
`2.4.7`; the release workflow builds and pushes the same image for
`linux/amd64` and `linux/arm64` to `ghcr.io/cypherbits/ha-spotiflac-addon`.

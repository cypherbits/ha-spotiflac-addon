# Verification record

Date: 2026-12-30

## Release metadata validation

Command:

```bash
python scripts/validate_release.py
```

Result:

```text
Release validation passed: version 0.2.4, tag not set
```

The validator checks `repository.yaml`, the add-on `config.yaml` required
fields, the GHCR image name, slug, architectures, port mapping, option/schema
parity, package version, changelog section, and optional release tag match.

## Automated Docker suite

Command:

```bash
python scripts/run_tests.py
```

Result:

```text
==> Validate add-on and release metadata
Release validation passed: version 0.2.4, tag not set
==> Clean previous test containers
==> Build test images
==> Start mock registry and sidecar
==> Sidecar unit tests
Ran 24 tests in 0.113s
OK
==> Entrypoint root-only options test
Entrypoint read root-only options and started successfully.
==> Sidecar end-to-end tests
Ran 5 tests in 1.423s
OK
==> Stop and remove test containers
All test suites passed.
```

The suite runs against Mornye 2.4.7, pinned as:

```text
ghcr.io/mornyeapp/mornye-python:2.4.7@sha256:da3c3d0975bdd59f3bf69dd787e7dc310111527b4a1a2c38be164345970f515b
```

The container under test uses the shared entrypoint and a mounted
`/data/options.json`, matching the Home Assistant add-on path. The tests cover
authentication, metadata endpoints, Range/HEAD, capacity, expiry, cancellation
cleanup, stale-directory cleanup, ffprobe normalization, option mapping,
environment mode, token validation, log level parsing and validation,
root-only options handling, browser solver patch idempotency, real Mornye
extension installation, real download, `ffprobe`, `ffmpeg -ss` seeking, and
HTTP ranges.

## Required add-on Public URL

Version `0.2.4` places `public_url` directly below the sidecar token in the
add-on configuration and requires it when running from Home Assistant options.
The value must be a non-empty `http://` or `https://` URL. Generic Docker
deployments may still omit `SPOTIFLACD_PUBLIC_URL`.

Unit tests verify that add-on options without `public_url` are rejected, that
URLs without an `http(s)` scheme are rejected, and that generic environment
mode still starts without `public_url`.

## Service order and session logging

Version `0.2.3` moves Deezer ahead of Amazon and Apple Music in the default
service order, so a long Apple failure does not delay a working fallback.
Sidecar lifecycle logs are emitted at INFO independently of Mornye verbosity
and show the provider, codec, duration, and size when a session becomes ready
and when it closes. The unit suite verifies the new default order.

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

Verified against the real Mornye 2.4.7 runtime with the installed `utilities`
extension:

```text
patch_applied= True
flag_present= True
flag_count= 1
```

## Home Assistant root-only options regression

Home Assistant writes `/data/options.json` as root with restricted
permissions. Version `0.1.1` changed `docker-entrypoint.sh` to copy the options
file to a private runtime file owned by the unprivileged sidecar user before
dropping privileges.

The `entrypoint-test` service creates `/data/options.json` with
`root:root` and mode `0600`, starts the real entrypoint, and verifies that
`/healthz` responds.

## Generic Docker smoke test

The same image is built and started through `compose.yaml` with environment
configuration. The Mornye runtime version is verified through `/v1/info` as
`2.4.7`; the release workflow builds and pushes the same image for
`linux/amd64` and `linux/arm64` to `ghcr.io/cypherbits/ha-spotiflac-addon`.

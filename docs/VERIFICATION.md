# Verification record

Date: 2026-12-30

## Release metadata validation

Command:

```bash
python scripts/validate_release.py
```

Result:

```text
Release validation passed: version 0.2.1, tag not set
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
Release validation passed: version 0.2.1, tag not set
==> Clean previous test containers
==> Build test images
==> Start mock registry and sidecar
==> Sidecar unit tests
Ran 17 tests in 0.102s
OK
==> Entrypoint root-only options test
Entrypoint read root-only options and started successfully.
==> Sidecar end-to-end tests
Ran 5 tests in 1.403s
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
root-only options handling, real Mornye extension installation, real download,
`ffprobe`, `ffmpeg -ss` seeking, and HTTP ranges.

## Log level configuration

The add-on option `log_level` and environment variable
`SPOTIFLACD_MORNYE_LOG_LEVEL` accept `debug`, `info`, `warning`, or `error`.
`warning` is the default. Unit tests verify the default, every supported
level, case-insensitive parsing, invalid value rejection, and the mapping from
Home Assistant options to the environment.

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

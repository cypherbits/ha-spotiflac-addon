# Verification record

Date: 2026-12-30

## Release metadata validation

Command:

```bash
python scripts/validate_release.py
```

Result:

```text
Release validation passed: version 0.1.1, tag not set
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
Release validation passed: version 0.1.1, tag not set
==> Clean previous test containers
==> Build test images
==> Start mock registry and sidecar
==> Sidecar unit tests
Ran 15 tests in 0.104s
OK
==> Entrypoint root-only options test
Entrypoint read root-only options and started successfully.
==> Sidecar end-to-end tests
Ran 5 tests in 1.399s
OK
==> Stop and remove test containers
All test suites passed.
```

The container under test uses the shared entrypoint and a mounted
`/data/options.json`, matching the Home Assistant add-on path. The tests cover
authentication, metadata endpoints, Range/HEAD, capacity, expiry, cancellation
cleanup, stale-directory cleanup, ffprobe normalization, option mapping,
environment mode, token validation, root-only options handling, real Mornye
extension installation, real download, `ffprobe`, `ffmpeg -ss` seeking, and
HTTP ranges.

## Home Assistant root-only options regression

Home Assistant writes `/data/options.json` as root with restricted
permissions. Version `0.1.1` changes `docker-entrypoint.sh` to copy the options
file to a private runtime file owned by the unprivileged sidecar user before
dropping privileges.

The `entrypoint-test` service creates `/data/options.json` with
`root:root` and mode `0600`, starts the real entrypoint, and verifies that
`/healthz` responds. This test failed on the previous entrypoint ordering and
passes after the fix.

## Generic Docker smoke test

The same image was built and started through `compose.yaml` with environment
configuration on host port `18765` and extension sync disabled:

```text
health: {"status":"ok","service":"spotiflacd","version":"0.1.1"}
info: {'service': 'spotiflacd', 'mornye_version': '2.3.7', 'metadata_ready': True}
```

Container log confirmed:

```text
Starting spotiflacd on 0.0.0.0:8765 using environment
GET /healthz 200 OK
GET /v1/info 200 OK
```

The generic Compose stack was stopped and its volume removed after the smoke
test.

## Release image

The `v0.1.1` tag triggers the release workflow, which builds and pushes
`linux/amd64` and `linux/arm64` images to
`ghcr.io/cypherbits/ha-spotiflac-addon`. The base Mornye image manifest was
verified to contain both `linux/amd64` and `linux/arm64`.

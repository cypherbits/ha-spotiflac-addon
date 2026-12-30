# SpotiFLACd for Home Assistant and Docker

A self-contained **SpotiFLAC/Mornye playback sidecar** for the
[`spotiflac` Music Assistant provider](https://github.com/cypherbits/mass-spotiflac-provider).
The same repository and the same multi-architecture image provide:

- a **Home Assistant add-on** for Home Assistant OS / Supervised;
- a **generic Docker image** for Docker Compose, Portainer, or any container
  manager.

The sidecar runs Mornye 2.4.7 with Python, Node.js, FFmpeg, and Chromium from
the pinned official Mornye image. It resolves Spotify metadata, downloads a
track with configured Mornye extensions, probes the audio with `ffprobe`, and
serves a temporary seekable HTTP stream to Music Assistant.

## Architecture

```text
Music Assistant 2.11.1
  └─ spotiflac provider
        │ HTTP + bearer token
        ▼
  spotiflacd (Home Assistant add-on or Docker container)
        ├─ /v1/search, /v1/tracks, /v1/albums, /v1/artists
        ├─ POST /v1/streams → Mornye download into a private session
        ├─ GET/HEAD /v1/streams/{id} → audio with Range support
        └─ Mornye engine → configured SpotiFLAC/Mornye extensions
              └─ provider CDN / configured gateway
```

The sidecar does not contain the Music Assistant provider. Install the
provider separately; it only needs the sidecar URL and bearer token.

## Option 1: Home Assistant add-on

The add-on pulls the prebuilt multi-architecture image from GHCR and supports
`amd64` and `aarch64`.

### Install

1. In Home Assistant open **Settings → Add-ons → Add-on store**.
2. Open the three-dot menu and choose **Repositories**.
3. Add:

   ```text
   https://github.com/cypherbits/ha-spotiflac-addon
   ```

4. Reload the add-on store, find **SpotiFLACd**, and install it.
5. Open the add-on **Configuration** tab and set **Sidecar token** and
   **Public URL**. Use a long random token, for example:

   ```text
   openssl rand -hex 32
   ```

   Set **Public URL** to the Home Assistant LAN address, for example:

   ```text
   http://192.168.1.100:8765
   ```

   Do not use `localhost`: Music Assistant's FFmpeg must reach this URL.
6. Start the add-on.
7. In Music Assistant add the **SpotiFLAC** music source with:
   - **Sidecar URL:** the same LAN URL, for example `http://192.168.1.100:8765`
   - **Sidecar token:** the same token
   - **Playback quality:** `Lossless` or `Hi-Res lossless`

The add-on publishes port `8765` on the Home Assistant host. Use a static IP
or a DHCP reservation for Home Assistant so the URL stays stable. Do not
expose this port directly to the internet.

The Home Assistant add-on always uses the bounded **cache** storage mode.
Permanent readable archives are a Docker Compose feature.

### Add-on options

| Option | Default | Purpose |
|---|---|---|
| `token` | required | Bearer token shared with the Music Assistant provider |
| `public_url` | required | Reachable LAN base URL for audio streams, for example `http://192.168.1.100:8765`; do not use `localhost` |
| `services` | `ext:qobuz-web,ext:tidal-web,ext:deezer,ext:amazon,ext:apple-music,ext:beatport` | Mornye services in priority order |
| `session_ttl_seconds` | `900` | Idle playback session lifetime |
| `max_sessions` | `2` | Maximum prepared or active sessions |
| `max_wait_seconds` | `30` | Wait for a free session slot before returning `503` |
| `download_timeout_seconds` | `300` | Per-track Mornye download timeout |
| `cleanup_interval_seconds` | `60` | Expired-session cleanup interval |
| `log_level` | `warning` | Mornye/provider log detail: `debug`, `info`, `warning`, or `error` |
| `cache_enabled` | `true` | Keep completed downloads under `/data/cache` for reuse |
| `cache_ttl_days` | `30` | Days since last access before a cached track is removed |
| `cache_max_gb` | `20.0` | Maximum cache size in GiB; least-recently-used tracks are evicted first |
| `progressive_streaming` | `false` | Start FLAC playback from a growing partial file when it is safely probeable; falls back to buffered playback |
| `sync_extensions` | `true` | Install/update extensions from the registry at startup |
| `lossless_quality` | `LOSSLESS` | Mornye tier for the provider's lossless setting |
| `hi_res_quality` | `HI_RES_LOSSLESS` | Mornye tier for the provider's Hi-Res setting |
| `registry` | official Mornye unified registry | Registry JSON URL(s), comma-separated |
| `extension_update_interval` | `3600` | Registry recheck interval in seconds; `0` disables periodic checks |
| `allow_private_network` | `false` | Allow extensions to reach LAN endpoints |

Add-on data persists in `/data`:

- `/data/mornye` — Mornye state and installed extensions.
- `/data/tmp` — temporary playback sessions, removed after playback or expiry.
- `/data/cache` — persistent completed downloads, retained across plays and restarts.

## Option 2: Docker Compose or Portainer

The generic image is published at:

```text
ghcr.io/cypherbits/ha-spotiflac-addon:latest
ghcr.io/cypherbits/ha-spotiflac-addon:0.5.0
```

Use a pinned version such as `0.5.0` in production.

### Docker Compose

```bash
cp .env.example .env
# edit .env and set SPOTIFLACD_TOKEN
docker compose pull
docker compose up -d
docker compose logs -f spotiflacd
```

The Compose file publishes `${SPOTIFLACD_HOST_PORT:-8765}:8765`, mounts the
host folder `${SPOTIFLACD_DATA_PATH:-./spotiflac-data}` at `/data`, and passes
all settings as environment variables. Compose defaults to the permanent,
human-readable **archive** mode. `build: .` is included so
`docker compose up --build` also works from a checkout; pulled releases do not
need it.

The host folder holds the archive, the SQLite index, temporary sessions, and
Mornye state. Back it up if you want to preserve the archive and its index.
Make sure it is writable by `PUID:PGID` (default `1000:1000`). For an existing
named-volume installation, stop the container, copy the volume contents into
the host folder, set ownership, and start again with the bind mount.

### Portainer

Create a new **Stack**, paste the `compose.yaml` service definition, and set
the environment variables in the Portainer UI. At minimum:

```text
SPOTIFLACD_TOKEN=<long-random-token>
```

Then deploy. No build step or local source is required.

### Generic environment variables

| Variable | Default | Purpose |
|---|---|---|
| `SPOTIFLACD_TOKEN` | required | Bearer token shared with the Music Assistant provider |
| `SPOTIFLACD_HOST_PORT` | `8765` | Host port mapped to container port `8765` by the example Compose file |
| `SPOTIFLACD_IMAGE_TAG` | `latest` | Image tag used by the example Compose file |
| `SPOTIFLACD_DATA_PATH` | `./spotiflac-data` | Host folder mounted at `/data` by the example Compose file |
| `SPOTIFLACD_STORAGE_MODE` | `archive` in Compose | `archive` keeps readable files permanently; `cache` uses the bounded TTL/LRU cache |
| `SPOTIFLACD_CONFIG_SOURCE` | `env` in Compose | `env` ignores a restored add-on `options.json`; add-on mode forces `cache` |
| `SPOTIFLACD_SERVICES` | `ext:qobuz-web,ext:tidal-web,ext:deezer,ext:amazon,ext:apple-music,ext:beatport` | Mornye services in priority order |
| `SPOTIFLACD_SESSION_TTL_SECONDS` | `900` | Idle session lifetime |
| `SPOTIFLACD_MAX_SESSIONS` | `2` | Maximum concurrent sessions |
| `SPOTIFLACD_MAX_WAIT_SECONDS` | `30` | Wait for a session slot |
| `SPOTIFLACD_DOWNLOAD_TIMEOUT_SECONDS` | `300` | Per-track download timeout |
| `SPOTIFLACD_CLEANUP_INTERVAL_SECONDS` | `60` | Cleanup interval |
| `SPOTIFLACD_MORNYE_LOG_LEVEL` | `warning` | Mornye/provider log detail: `debug`, `info`, `warning`, or `error` |
| `SPOTIFLACD_CACHE_ENABLED` | `true` | Cache-mode only: enable the bounded `/data/cache` store |
| `SPOTIFLACD_CACHE_TTL_DAYS` | `30` | Cache-mode only: days since last access before removal |
| `SPOTIFLACD_CACHE_MAX_GB` | `20` | Cache-mode only: maximum cache size in GiB |
| `SPOTIFLACD_ARCHIVE_DIR` | `/data/archive` | Archive root (inside the container) |
| `SPOTIFLACD_ARCHIVE_INDEX` | `/data/state/archive.sqlite3` | SQLite index kept outside the readable archive |
| `SPOTIFLACD_PROGRESSIVE_STREAMING` | `false` | Opt-in progressive FLAC streaming from a probeable partial `.flac.part` |
| `SPOTIFLACD_SYNC_EXTENSIONS` | `true` | Sync registry extensions at startup |
| `SPOTIFLACD_LOSSLESS_QUALITY` | `LOSSLESS` | Lossless quality tier |
| `SPOTIFLACD_HI_RES_QUALITY` | `HI_RES_LOSSLESS` | Hi-Res quality tier |
| `SPOTIFLACD_PUBLIC_URL` | empty | Optional externally reachable base URL |
| `MORNYE_REGISTRIES` | official unified registry | Registry JSON URL(s) |
| `MORNYE_EXT_UPDATE_INTERVAL` | `3600` | Registry recheck interval |
| `MORNYE_EXT_ALLOW_PRIVATE_NETWORK` | `0` | Set to `1` to allow LAN endpoints |
| `PUID` / `PGID` | `1000` / `1000` | Ownership applied to `/data` at startup |

In Home Assistant, the same options are read from `/data/options.json` and
mapped to these environment variables. In generic Docker they are read
directly from the environment.

## Remote Music Assistant provider

Configure the provider in Music Assistant with:

| Field | Value |
|---|---|
| Sidecar URL | `http://<sidecar-host>:8765` or an HTTPS reverse-proxy URL |
| Sidecar token | Same value as `SPOTIFLACD_TOKEN` / add-on `token` |
| Playback quality | `Lossless (FLAC / ALAC)` or `Hi-Res lossless` |

For a sidecar on another machine:

- Publish port `8765` on that machine or put it behind an HTTPS reverse proxy
  or private VPN.
- Restrict firewall access to the Music Assistant host.
- If a proxy or NAT changes the public host, set `SPOTIFLACD_PUBLIC_URL` on the
  sidecar so returned audio session URLs use the reachable address.
- The bearer token must not travel over plain HTTP on an untrusted network.

## Storage modes

Completed lossless downloads are persisted according to
`SPOTIFLACD_STORAGE_MODE`. Sessions in `/data/tmp` remain temporary and are
removed after playback or idle expiry; serving a session refreshes its idle
TTL, and an active stream is protected from cleanup. Lossy fallback results
are never persisted for lossless or Hi-Res requests.

### Archive mode (Docker Compose default)

Audio is stored permanently in a readable tree:

```text
/data/archive/
  <Artist>/
    <Album> (<Year>)/
      01 - <Title> [<track_id>] [<quality>].flac
/data/state/archive.sqlite3
```

The SQLite index maps `(track_id, quality)` to the relative file path and
stores display metadata. `GET /v1/info` reports `storage_mode: "archive"`.
Multidisc albums use a `Disc N` folder. Missing metadata falls back to
`Unknown Artist` / `Unknown Album` / `Unknown Title`, and unsafe names are
sanitized. The `[track_id]` and `[quality]` suffixes keep files unique and
make the quality variant visible.

Archive entries are never deleted automatically by TTL, size limits, session
cleanup, or startup. A file that becomes invalid is kept; a later successful
download moves the invalid copy to `/data/state/quarantine` before replacing
it at the readable path. The index is separate from the audio tree, so backup
both `/data/archive` and `/data/state/archive.sqlite3`. Do not rename or move
archived files manually; the sidecar resolves them through the index.

### Cache mode (Home Assistant add-on)

Completed downloads are moved to `/data/cache/<track_id>/<quality>/` and
reused on later plays. A cache hit creates a new playback session without
calling Mornye again. The cache key includes the quality tier, so a lossless
download is not reused for a Hi-Res request.

Cached files are retained until `cache_ttl_days` pass without access or until
the cache exceeds `cache_max_gb`; in that case the least recently used tracks
are removed first. Files referenced by active sessions are protected from
cleanup. Corrupt or incomplete cache entries are ignored and downloaded again.

To select cache mode in Docker Compose, set `SPOTIFLACD_STORAGE_MODE=cache` in
`.env`. The Home Assistant add-on always forces cache mode.

### Progressive streaming (opt-in)

Set `SPOTIFLACD_PROGRESSIVE_STREAMING=true` (or the add-on option
`progressive_streaming`) to start playback before the download finishes. It is
off by default.

When enabled and no cached/archived file exists, the sidecar starts the Mornye
download in the background and watches for a single growing
`audio.flac.part`. As soon as a snapshot of its prefix is probeable as FLAC,
the session is returned and the HTTP response streams the growing file without
`Content-Length`. Everything else keeps the normal buffered flow: M4A or
MP4 downloads, segmented `.segN.part` downloads, non-probeable partial files,
provider failures, and unavailable metadata fall back to waiting for the
complete file.

Limits of this mode:

- Only FLAC partial files are streamed early; lossy fallback containers stay
  buffered.
- Initial `GET` starts before the total size is known (`size_bytes` is `0`
  until completion). `Range` from byte 0 and ordinary `GET` stream early;
  `HEAD` and `Range` from a non-zero offset or suffix wait for completion and
  then use the normal seekable response.
- A provider failure after playback has started ends the open response early
  and marks the session with `download_failed`.
- The final `ffprobe` still runs before writing the cache or archive entry;
  the active HTTP stream keeps reading the already-open file while it is
  persisted.
- Cache/archive replay stays unchanged and never uses progressive mode.

## Releases

Each release is tagged as `vMAJOR.MINOR.PATCH`. The release workflow:

1. validates that the tag matches `spotiflacd/config.yaml` and the package
   version;
2. runs the full test suite;
3. builds and pushes `linux/amd64` and `linux/arm64` images to GHCR;
4. creates a GitHub release.

`spotiflacd/config.yaml` is the version source of truth for Home Assistant.
The Supervisor pulls the image tag matching its `version`.

Dependabot checks GitHub Actions and the Docker base image references weekly
and opens pull requests for updates. The Mornye image is pinned by tag and
digest so an update is explicit and testable before release.

## Tests

```bash
python -m pip install pyyaml
python scripts/run_tests.py
```

The suite:

- validates add-on metadata and version consistency;
- builds the real container image and starts it with a Home Assistant-style
  `/data/options.json`;
- runs 82 unit tests covering auth, metadata routes, Range/HEAD parsing,
  session capacity, idle expiry, active-stream protection, cancelled waits,
  cancellation cleanup, ffprobe normalization, log level parsing, the browser
  WebGL compatibility patch, the persistent cache, archive paths and index,
  quarantine, crash recovery, config source selection, progressive session
  lifecycle/fallback/error handling, and the shared entrypoint;
- verifies that the entrypoint starts with a root-only, mode `0600`
  `/data/options.json`, matching Home Assistant;
- runs 7 end-to-end tests against a real Mornye runtime and mock registry for
  cache, archive, buffered, and progressive containers, including real
  download, HTTP ranges, `ffmpeg -ss` seeking, readable archive layout, SQLite
  entries, replay without rewriting the archived file, and a throttled
  provider benchmark showing time to first byte before completion.

See [`docs/VERIFICATION.md`](docs/VERIFICATION.md) for recorded results.

## Repository layout

```text
spotiflacd/                    Home Assistant add-on folder
  config.yaml                  add-on metadata, options, schema, port
  Dockerfile                   optional local build of the add-on folder
  docker-entrypoint.sh         prepares /data and drops privileges
  run.py                       reads HA options or environment, starts uvicorn
  spotiflacd/                  sidecar source code
  translations/en.yaml         option labels and descriptions
  CHANGELOG.md
Dockerfile                     shared image built by CI
compose.yaml                   generic Docker Compose / Portainer example
compose.test.yaml              test stack
tests/                         unit, end-to-end, mock registry
scripts/                       test runner and release validator
repository.yaml                Home Assistant add-on repository metadata
```

## Security and limitations

- **Buffered playback:** the sidecar downloads the complete track before
  serving it.
- **Storage growth:** playback sessions are temporary and deleted after
  playback or expiry. Cache mode is bounded by `cache_ttl_days` and
  `cache_max_gb`. Archive mode retains lossless downloads permanently and has
  no automatic size limit, so monitor the host folder's free space.
- **No public exposure by default:** run on a trusted LAN or VPN. Use TLS for
  any remote access.
- **Extension-dependent:** metadata and download quality depend on the
  configured Mornye extensions and services. Interactive browser verification
  is not exposed through a UI here; extensions that require it return
  `download_failed`.
- **Independent project:** not an official Music Assistant, Home Assistant, or
  SpotiFLAC package. Respect the terms and rights applicable to any source you
  configure.

## License

MIT. See [`LICENSE`](LICENSE).

# Changelog

## 0.5.0

- Add opt-in progressive FLAC streaming (`progressive_streaming` /
  `SPOTIFLACD_PROGRESSIVE_STREAMING`, default off). When a single growing
  `audio.flac.part` is probeable, the session starts before the download
  completes and streams without a known total size. Other formats, segmented
  downloads, and probing failures keep the existing buffered path.
- Keep `Range` from non-zero offsets, suffix ranges, and `HEAD` reliable by
  waiting for download completion; error and cancellation paths clean up
  background downloads without releasing slots or locks incorrectly.
- Add a throttled mock provider and end-to-end benchmark covering buffered
  versus progressive time to first byte.

## 0.4.0

- Add a permanent `archive` storage mode for Docker Compose. Completed
  lossless downloads are stored in a readable artist/album tree under
  `/data/archive` with a separate SQLite index at
  `/data/state/archive.sqlite3`.
- Make Docker Compose default to `archive` and mount a host folder
  (`SPOTIFLACD_DATA_PATH`, default `./spotiflac-data`) at `/data`.
- Keep the Home Assistant add-on on the bounded cache mode; add-on startup
  forces cache mode and explicit `SPOTIFLACD_CONFIG_SOURCE=env` prevents a
  restored `options.json` from changing Compose behaviour.
- Never auto-delete archive entries; quarantine invalid files and recover
  pending index writes without removing audio.
- Report `storage_mode` from `GET /v1/info`.

## 0.3.3

- Expose `active_streams` per session in `GET /v1/sessions` so clients can
  detect sessions that are still serving audio.
- Reject `DELETE /v1/sessions/{session_id}` with HTTP 409 `session_busy` while
  an audio stream is in flight; pass `force=true` to delete anyway.
- Add `artist_names` lists to track and album responses alongside the existing
  joined `artists` string.

## 0.3.2

- Make the playback session TTL idle-based: serving `GET` or `HEAD` refreshes
  the expiry, and an in-flight audio response is protected from expiry and
  cleanup.
- Make requests waiting for a session slot check expired sessions while they
  wait, so an expiring session frees capacity immediately instead of waiting
  for the next cleanup interval.
- Log active session details when capacity is exhausted to make stuck sessions
  easier to diagnose.
- Ensure cancelled slot waits do not consume capacity.

## 0.3.1

- Protect cache files referenced by active playback sessions from TTL and
  size-limit cleanup.
- Serialize cache misses for the same track and quality so concurrent requests
  do not download or replace the entry twice.
- Sanitize cache keys so dot-only or malformed quality values cannot escape
  the cache root.
- Do not cache lossy fallback results for lossless/Hi-Res requests.
- Report the provider that actually succeeded instead of always attributing
  the download to the first configured service.
- Reject `public_url` values containing a path, query, or fragment.
- Avoid recursive `chown` of storage directories when ownership is unchanged.

## 0.3.0

- Add a persistent track cache under `/data/cache`, keyed by Spotify track id
  and quality tier. Replaying a cached track creates a new playback session
  without downloading it again.
- Add `cache_enabled`, `cache_ttl_days`, and `cache_max_gb` options with
  environment equivalents. Cache cleanup removes expired entries and evicts
  least-recently-used tracks when the size limit is exceeded.
- Session cleanup no longer deletes cached audio; temporary session
  directories remain limited to `/data/tmp`.

## 0.2.4

- Require `public_url` in the Home Assistant add-on and place it directly
  below the sidecar token. It must be a reachable HTTP(S) LAN URL; using
  `localhost` is not supported for FFmpeg playback.
- Keep `SPOTIFLACD_PUBLIC_URL` optional for generic Docker deployments.

## 0.2.3

- Reorder the default Mornye services so Deezer is tried before Amazon and
  Apple Music, avoiding a long Apple failure before a working fallback.
- Make concise sidecar session lifecycle logs visible at INFO, including
  provider, codec, duration, and size, without increasing Mornye verbosity.

## 0.2.2

- Enable software WebGL (`--enable-unsafe-swiftshader`) for Mornye's
  browser-based Turnstile verification. GPU-less containers reported WebGL as
  `null`, which caused verification challenges to fail even though the solver
  clicked the checkbox.
- Apply the solver patch at startup without modifying the installed
  `utilities` extension; the wrapper is idempotent and optional.

## 0.2.1

- Add a configurable Mornye/provider log level (`debug`, `info`, `warning`,
  or `error`; `warning` by default) in the Home Assistant add-on and generic
  Docker environment.
- Clarify the sidecar download failure message so it points to the provider
  error in the sidecar log.

## 0.2.0

- Update Mornye-Python from 2.3.7 to 2.4.7 using the pinned official image
  digest.
- Add Dependabot updates for GitHub Actions and Docker base images.

## 0.1.1

- Fix Home Assistant startup when `/data/options.json` is root-owned with
  restricted permissions. The entrypoint now reads options while privileged
  and passes a private copy to the unprivileged sidecar process.
- Add a regression test for root-only add-on options.

## 0.1.0

- Initial SpotiFLACd release.
- Home Assistant add-on and generic multi-architecture Docker image from the
  same codebase.
- Home Assistant options file and environment-variable configuration modes.
- Bearer-protected metadata API and temporary seekable playback sessions.

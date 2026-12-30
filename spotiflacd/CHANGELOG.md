# Changelog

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

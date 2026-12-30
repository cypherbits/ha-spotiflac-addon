"""Domain errors for spotiflacd."""

from __future__ import annotations


class SpotiflacdError(Exception):
    """Base class for errors returned by the sidecar."""

    code = "internal_error"
    status_code = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class UnauthorizedError(SpotiflacdError):
    """The request is missing a valid bearer token."""

    code = "unauthorized"
    status_code = 401


class InvalidRequestError(SpotiflacdError):
    """The caller sent an invalid identifier or parameter."""

    code = "invalid_request"
    status_code = 422


class MetadataUnavailableError(SpotiflacdError):
    """Mornye metadata support is not installed or not reachable."""

    code = "metadata_unavailable"
    status_code = 503


class TrackNotFoundError(SpotiflacdError):
    """The requested media item does not exist in the metadata catalog."""

    code = "not_found"
    status_code = 404


class DownloadFailedError(SpotiflacdError):
    """Mornye could not resolve or download a playable track."""

    code = "download_failed"
    status_code = 502


class DownloadTimeoutError(SpotiflacdError):
    """A download exceeded the configured timeout."""

    code = "download_timeout"
    status_code = 504


class AudioProbeError(SpotiflacdError):
    """The downloaded file could not be inspected as audio."""

    code = "invalid_audio"
    status_code = 502


class SessionCapacityError(SpotiflacdError):
    """All playback session slots stayed busy past the wait timeout."""

    code = "capacity_exhausted"
    status_code = 503


class SessionNotFoundError(SpotiflacdError):
    """The playback session is unknown, expired, or already closed."""

    code = "session_not_found"
    status_code = 404


class SessionBusyError(SpotiflacdError):
    """The playback session is still serving an active audio stream."""

    code = "session_busy"
    status_code = 409


class InvalidRangeError(SpotiflacdError):
    """The HTTP Range header cannot be satisfied for the session file."""

    code = "invalid_range"
    status_code = 416

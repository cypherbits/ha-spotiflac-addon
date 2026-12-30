/*
 * Deterministic download extension for integration tests.
 * It accepts the synthetic catalog track and downloads a generated FLAC.
 */
function trackFromOptions(options) {
  return (options && options.track) || {};
}

function checkAvailability(isrc, trackName, artistName, options) {
  var track = trackFromOptions(options);
  var id = String(track.id || "");
  if (id !== "mocktrack1" && String(isrc || "") !== "TEST00000001") {
    return { available: false, reason: "not the synthetic test track" };
  }
  return {
    available: true,
    track_id: "mocktrack1",
    prepared_context: { host_track: track }
  };
}

function download(trackID, quality, outputPath, onProgress, options) {
  var track = trackFromOptions(options);
  var prepared = options && options.preparedContext;
  if (prepared && prepared.host_track) {
    track = prepared.host_track;
  }
  if (onProgress) onProgress(10);
  var transfer = file.download("http://mock-registry:8080/tone.flac", outputPath, {});
  if (!transfer || !transfer.success) {
    return {
      success: false,
      error_message: "mock transfer failed: " + (transfer && transfer.error || "unknown error"),
      error_type: "download_error"
    };
  }
  if (onProgress) onProgress(100);
  return {
    success: true,
    file_path: transfer.path || outputPath,
    title: String(track.name || track.title || "Test Tone"),
    artist: String(track.artists || "Mock Artist"),
    album: String(track.album_name || track.album || "Mock Album"),
    album_artist: "Mock Artist",
    duration_ms: Number(track.duration_ms || 4000),
    isrc: String(track.isrc || "TEST00000001"),
    track_number: Number(track.track_number || 1),
    disc_number: Number(track.disc_number || 1),
    release_date: "2026-01-02",
    cover_url: "https://example.test/cover.jpg"
  };
}

registerExtension({
  initialize: function () {
    return { success: true };
  },
  cleanup: function () {},
  checkAvailability: checkAvailability,
  download: download
});

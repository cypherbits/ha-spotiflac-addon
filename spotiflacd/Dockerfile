# Optional local build for the Home Assistant add-on folder.
# The add-on normally pulls the prebuilt multi-architecture image from GHCR.
FROM ghcr.io/mornyeapp/mornye-python:2.4.7@sha256:da3c3d0975bdd59f3bf69dd787e7dc310111527b4a1a2c38be164345970f515b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/spotiflacd \
    MORNYE_DATA_DIR=/data/mornye \
    MORNYE_REGISTRIES=https://raw.githubusercontent.com/mornyeapp/Mornye-Extension/main/registry-unified.json \
    MORNYE_PROGRESS_BARS=0 \
    SPOTIFLACD_DATA_DIR=/data/mornye \
    SPOTIFLACD_TEMP_DIR=/data/tmp \
    SPOTIFLACD_CACHE_DIR=/data/cache \
    SPOTIFLACD_ARCHIVE_DIR=/data/archive \
    SPOTIFLACD_ARCHIVE_INDEX=/data/state/archive.sqlite3 \
    SPOTIFLACD_HOST=0.0.0.0 \
    SPOTIFLACD_PORT=8765

RUN mkdir -p /opt/spotiflacd /data/mornye /data/tmp /data/cache /data/archive /data/state \
    && chown -R mornye:mornye /data /opt/spotiflacd

COPY spotiflacd /opt/spotiflacd/spotiflacd
COPY run.py /opt/spotiflacd/run.py
COPY docker-entrypoint.sh /usr/local/bin/spotiflacd-entrypoint
RUN chmod 0755 /usr/local/bin/spotiflacd-entrypoint

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/spotiflacd-entrypoint"]
CMD ["python", "/opt/spotiflacd/run.py"]

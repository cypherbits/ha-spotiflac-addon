FROM ghcr.io/mornyeapp/mornye-python@sha256:f1f479b6d128c3497b79636ea2fbea9c5f45f62e40c3b1202e83b8ca0a9e8bfa

COPY tests/mock_registry /opt/mock_registry

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "/opt/mock_registry/server.py"]

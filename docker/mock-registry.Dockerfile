FROM ghcr.io/mornyeapp/mornye-python:2.4.7@sha256:da3c3d0975bdd59f3bf69dd787e7dc310111527b4a1a2c38be164345970f515b

COPY tests/mock_registry /opt/mock_registry

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "/opt/mock_registry/server.py"]

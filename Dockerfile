# syntax=docker/dockerfile:1
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml ./
COPY src ./src
RUN python -m venv /opt/ttywall && /opt/ttywall/bin/pip install .

FROM python:3.13-slim
LABEL org.opencontainers.image.title="ttywall" \
      org.opencontainers.image.description="Text-mode wall/desk status dashboard for text terminals, served to display clients over TLS" \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/ttywall/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    TTYWALL_CLIENT_DIR=/app/client
COPY --from=build /opt/ttywall /opt/ttywall
# The display client and its installer are served by the server at /client/*.
COPY client /app/client
# Fixed non-root uid; nothing is written outside /tmp and /data, so the root
# filesystem can be read-only (mount an emptyDir/tmpfs on /tmp, a volume on /data).
RUN groupadd --system --gid 10001 ttywall \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ttywall \
 && install -d -o 10001 -g 10001 -m 0750 /data
USER 10001:10001
WORKDIR /data
EXPOSE 8080 8443
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/livez', timeout=2).status == 200 else 1)"]
CMD ["python", "-m", "ttywall", "--config", "/config/ttywall.yaml"]

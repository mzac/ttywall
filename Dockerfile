# syntax=docker/dockerfile:1
# talosctl for the `talos` source (it only runs read commands from a fixed allow-list): the official multi-arch image.
ARG TALOSCTL_VERSION=v1.14.8
FROM ghcr.io/siderolabs/talosctl:${TALOSCTL_VERSION} AS talosctl

FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml ./
COPY src ./src
RUN python -m venv /opt/ttywall && /opt/ttywall/bin/pip install ".[satellites]" \
 # Pillow (graphics pages, D26) must come as a wheel with FreeType; the server runs text-only without it.
 && /opt/ttywall/bin/python -c "from PIL import features; assert features.check('freetype2')"

FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
LABEL org.opencontainers.image.title="ttywall" \
      org.opencontainers.image.description="Text-mode wall/desk status dashboard for text terminals, served to display clients over TLS" \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/ttywall/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    TTYWALL_CLIENT_DIR=/app/client
# ffmpeg: RTSP cameras of the `camera` and `protect` sources (#150). Only the binary and its libraries (about 80 MB).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && ffmpeg -version | head -1
COPY --from=build /opt/ttywall /opt/ttywall
COPY --from=talosctl /talosctl /usr/local/bin/talosctl
# The display client and its installer are served by the server at /client/*.
COPY client /app/client
# The documentation shown by the web interface at /help (the same files as in the repository).
COPY docs /app/docs
# No USER line on purpose (docs/architecture.md 3.8): `python -m ttywall` looks at its uid. Started as root (Home
# Assistant Supervisor, plain `docker run`) it fixes the ownership of /data and drops to uid/gid 10001 before it opens
# any socket or file; started as a non-root user (Kubernetes runAsNonRoot, `--user 10001`, rootless Docker) it just
# runs. Nothing is written outside /tmp and /data, so the root filesystem can be read-only (tmpfs on /tmp, volume on /data).
RUN groupadd --system --gid 10001 ttywall \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ttywall \
 && install -d -o 10001 -g 10001 -m 0750 /data
WORKDIR /data
EXPOSE 8080 8443
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/livez', timeout=2).status == 200 else 1)"]
# The bootstrap file is optional: /config/ttywall.yaml is used when it exists (or TTYWALL_CONFIG / --config).
CMD ["python", "-m", "ttywall"]

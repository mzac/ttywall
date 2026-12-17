# Changelog

All notable changes to ttywall. Versions are the image tags (`ghcr.io/mzac/ttywall:X.Y.Z`); the Home Assistant
app's `version` follows them.

## 0.2.0 (not released yet)

* The settings store (SQLite in `/data`, encrypted secrets) and the web interface: sign-in, first-run setup,
  sources, alerts, MQTT and general settings, displays, history, backup and restore.
* Display devices pair with the server and connect over TLS (WebSocket, protocol v2); one installer script.
* Source plugins: Home Assistant, Kubernetes, Icinga, UniFi, LibreNMS, Tailscale, Talos.
* Three deployments from one image (amd64, aarch64): Home Assistant app (ingress sign-in, MQTT from the
  Supervisor), Docker Compose, Kubernetes (Helm chart and plain manifests). The image starts as root only to
  fix `/data` ownership and then runs as uid 10001.

#!/bin/sh
# shellcheck shell=sh
# s14-web entrypoint (scenarios/S14-bad-image/image/Dockerfile). Runs inside the container only.
# v1 ships /etc/s14/app.yaml; v3 does not, so it fails at start like an app whose new release
# expects a config file nobody created.
if [ ! -f /etc/s14/app.yaml ]; then
  echo "FATAL: config file /etc/s14/app.yaml not found"
  exit 1
fi
echo "s14-web ${S14_VERSION:-unknown} listening on :8080"
exec httpd -f -p 8080 -h /www

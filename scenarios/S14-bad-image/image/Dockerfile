# s14-web: the S14 test application (docs/specs/scenarios.md, S14). Built by setup.sh and pushed to
# the scenario's local registry. Two targets:
#   v1  healthy: finds its config file and serves /www with busybox httpd on :8080
#   v3  broken:  the config file is missing, so it prints
#       "FATAL: config file /etc/s14/app.yaml not found" and exits 1 at start
# There is deliberately no v2: fault A points the Deployment at a tag the registry does not have.
# BASE_IMAGE is pinned by digest in scenario.env (PROBE_IMAGE).
ARG BASE_IMAGE=busybox:1.36.1@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662
FROM ${BASE_IMAGE} AS base
COPY index.html /www/index.html
COPY entrypoint.sh /entrypoint.sh
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]

FROM base AS v1
COPY app.yaml /etc/s14/app.yaml
ENV S14_VERSION=v1

FROM base AS v3
ENV S14_VERSION=v3

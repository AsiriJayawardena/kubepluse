# kubepulse-agent and kubepulse-canary images (ADR-0006): one multi-stage build, one image per
# binary. Build context: the repository root.
#
#   docker build -f agent/Dockerfile --target agent  -t kubepulse-agent:0.0.0-dev  .
#   docker build -f agent/Dockerfile --target canary -t kubepulse-canary:0.0.0-dev .
#
# Static binaries (CGO_ENABLED=0) on distroless static. The image default user is 65532; the
# chart runs the agent as root with every capability dropped (it must read root-owned 0600 files
# such as /etc/kubernetes/manifests) and the canary as 65532.

# golang:1.26.12-bookworm (pulled 2027-01-02) and distroless static-debian12:nonroot (pulled 2026-12-15), by multi-arch
# index digest. Keep Go on a release that still gets security fixes: CI fails on a critical one that has a fix.
ARG GO_IMAGE=golang:1.26.12-bookworm@sha256:d82c8c8dab5c865232fec0667bc1d1e7796800739ec1cac0c9ba88dd744adeb0
ARG BASE_IMAGE=gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab

FROM --platform=$BUILDPLATFORM ${GO_IMAGE} AS build
ARG TARGETOS
ARG TARGETARCH
ARG VERSION=0.0.0-dev
ARG COMMIT=unknown
ENV CGO_ENABLED=0 GOFLAGS=-trimpath GOTOOLCHAIN=local
WORKDIR /src/agent
COPY agent/go.mod agent/go.sum ./
RUN go mod download
COPY agent/ ./
RUN set -eu; \
    LDFLAGS="-s -w -X kubepulse.example.io/agent/internal/version.Version=${VERSION} -X kubepulse.example.io/agent/internal/version.Commit=${COMMIT}"; \
    for bin in kubepulse-agent kubepulse-canary; do \
      GOOS=${TARGETOS} GOARCH=${TARGETARCH} go build -ldflags "${LDFLAGS}" -o /out/${bin} ./cmd/${bin}; \
    done

FROM ${BASE_IMAGE} AS agent
LABEL org.opencontainers.image.title="kubepulse-agent" \
      org.opencontainers.image.description="KubePulse node agent" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /out/kubepulse-agent /kubepulse-agent
USER 65532:65532
ENTRYPOINT ["/kubepulse-agent"]

FROM ${BASE_IMAGE} AS canary
LABEL org.opencontainers.image.title="kubepulse-canary" \
      org.opencontainers.image.description="KubePulse canary" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /out/kubepulse-canary /kubepulse-canary
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/kubepulse-canary"]

# syntax=docker/dockerfile:1.7
#
# Dune: Awakening self-hosted server, for Docker Compose.
#
# The image holds everything of ours: the supervisor and web panel (runtime/),
# the service scripts and catalogues (core/), and mock-k8s compiled from
# source. Funcom's server is NOT in the image (it is not ours to redistribute):
# on first start the entrypoint downloads it with SteamCMD into /data and
# unpacks its images there; later starts only pick up game updates.
#
# Built and published as ghcr.io/deevian/dune-awakening-docker-compose by
# .github/workflows/image.yml. By hand, from the repository root:
#   docker build -f docker/Dockerfile -t dune-awakening .

# ---- mock-k8s: the Kubernetes API stand-in the Funcom Director talks to ----
FROM golang:1.27.5-bookworm AS mock-k8s
WORKDIR /src
COPY core/mock-k8s/go.mod core/mock-k8s/go.sum ./
RUN go mod download
COPY core/mock-k8s/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o /out/mock-k8s-go ./cmd/mock-k8s

# ---- offline_sim.so: the game's offline base catch-up on dedicated map servers ----
FROM debian:bookworm-slim AS native
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*
COPY core/native/offline_sim.c /src/
RUN mkdir -p /out \
 && gcc -O2 -Wall -Wextra -Werror -shared -fPIC -o /out/offline_sim.so /src/offline_sim.c -ldl -lpthread

# ---- runtime ----
FROM debian:bookworm-slim

LABEL org.opencontainers.image.source="https://github.com/Deevian/dune-awakening-docker-compose"
LABEL org.opencontainers.image.description="Dune: Awakening self-hosted server (Docker Compose)"
LABEL org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    DUNE_BASE_DIR=/data

# 32-bit libs run SteamCMD natively (/lib/ld-linux.so.2); patchelf re-points
# Funcom's musl binaries at their own loader after every unpack; Python 3.11
# runs the supervisor; tini is PID 1; libpq5 is for offline_sim.so.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        bash ca-certificates coreutils curl file gawk grep gzip iproute2 jq \
        lib32gcc-s1 lib32stdc++6 libpq5 openssl patchelf procps python3 sed tar tini tzdata util-linux \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*

# The game runs as uid/gid 988; the entrypoint starts as root only to make
# /data (a bind mount or volume) belong to it, then drops to it.
RUN groupadd --gid 988 dune \
 && useradd --uid 988 --gid 988 --home-dir /data --no-create-home --shell /bin/bash dune \
 # mock-k8s writes the Director's Kubernetes service-account token here.
 && mkdir -p /var/run/secrets/kubernetes.io/serviceaccount \
 && chown 988:988 /var/run/secrets/kubernetes.io/serviceaccount

COPY core/scripts /opt/dune/scripts
COPY core/data    /opt/dune/data
COPY runtime      /opt/dune/runtime
COPY --from=mock-k8s /out/mock-k8s-go /opt/dune/scripts/mock-k8s-go
COPY --from=native /out/offline_sim.so /opt/dune/lib/offline_sim.so
COPY docker/entrypoint.sh /usr/local/bin/dune-entrypoint
RUN chmod 0755 /usr/local/bin/dune-entrypoint /opt/dune/scripts/*.sh /opt/dune/runtime/dunectl.py \
 && rm -rf /opt/dune/runtime/tests

WORKDIR /data
STOPSIGNAL SIGTERM
# tini -g forwards signals to the whole process group, so the supervisor's
# orderly shutdown (game servers save first, Postgres last) actually runs.
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/usr/local/bin/dune-entrypoint"]

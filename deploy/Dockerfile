# Autonomy home base — dashboard + graph in one sovereign image.
#
# Built FROM SOURCE out of the repo checkout: no account, token, or login
# to any registry is required. Every external fetch (base image, PyPI,
# tailwind binary) is anonymous and operator-overridable via build args,
# so the whole build can be pointed at mirrors you control. No license
# check. See DEPLOY.md ("Sovereign distribution").
#
#   docker compose up                # from the repo root (preferred)
#   docker build -f deploy/Dockerfile -t autonomy-node .
#
# The agent containers (agents/Dockerfile*) are a separate, optional
# image family — this image is just the always-on dashboard/graph core.

ARG BASE_IMAGE=python:3.12-slim

# ── Stage 1: assemble /app, stamp the version, strip the git REMOTE ─────────
# The build context includes .git (see .dockerignore). This stage reads the
# commit hash + commit date to stamp /app/VERSION and then removes only the git
# REMOTE — never the whole .git. The runtime image below, and the autonomy-code
# volume it seeds, keep a working local repo, because the session launcher
# `git clone`s this tree to build the read-only /workspace/repo snapshot every
# session mounts (NODE-VOLUME-MODEL.md); a tree with no .git fails that clone and
# silently strips /workspace/repo — and graph/bd/tools with it — from every
# session. No remote means the node still never phones home. Both values come
# from the commit, so the build is reproducible and no version arg is passed in.
FROM ${BASE_IMAGE} AS appsrc
RUN apt-get update && apt-get install -y --no-install-recommends \
        git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app

# Tailwind standalone binary (anonymous GitHub release download; override
# TAILWIND_URL to point at your own mirror). Built once below into the CSS and
# carried into the runtime image for the entrypoint's --watch.
ARG TAILWIND_VERSION=v4.3.2
ARG TAILWIND_URL=""
RUN set -e; \
    if [ -z "$TAILWIND_URL" ]; then \
        arch="$(dpkg --print-architecture)"; \
        case "$arch" in \
            amd64) t=x64 ;; \
            arm64) t=arm64 ;; \
            *) echo "unsupported arch for tailwind: $arch" >&2; exit 1 ;; \
        esac; \
        TAILWIND_URL="https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-linux-${t}"; \
    fi; \
    curl -fsSL "$TAILWIND_URL" -o /usr/local/bin/tailwindcss; \
    chmod +x /usr/local/bin/tailwindcss

COPY . /app

# Version stamp: read the commit hash + commit DATE from the checkout being
# built. Both are deterministic per commit (reproducible image); the build
# takes no version arg and nobody passes anything. Then KEEP .git (the launcher
# clones REPO_ROOT to build /workspace/repo — see NODE-VOLUME-MODEL.md), point
# origin at the PUBLIC repository over HTTPS (no key, read-only), and gc to
# shrink the pack. The node fetches origin only as the operator's software
# update preference allows (tools/dashboard/software_update_settings.py):
# scheduled checks when "automatically check" is on, otherwise only when the
# operator clicks "Check for updates" (graph://89d3c8df-544 §6).
RUN set -e; \
    if [ ! -d /app/.git ]; then \
        echo "ERROR: build context has no .git; the version stamp needs a git checkout (git clone, not a source tarball)." >&2; \
        exit 1; \
    fi; \
    printf 'commit=%s\ncommit_date=%s\n' \
        "$(git -C /app rev-parse HEAD)" \
        "$(git -C /app show -s --format=%cI HEAD)" \
        > /app/VERSION; \
    git -C /app remote remove origin 2>/dev/null || true; \
    git -C /app remote add origin https://github.com/auto-network/autonomy.git; \
    git -C /app gc --prune=now --quiet

# Build the dashboard CSS once, at image build — no network at startup.
RUN /usr/local/bin/tailwindcss --cwd /app/tools/dashboard \
        -i tailwind.input.css -o static/tailwind.css --minify

# ── Stage 2: runtime image ─────────────────────────────────────────────────
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# git: graph ingest + worktree surfaces; sqlite3: operator debugging;
# curl: healthcheck; openssl: first-run TLS keypair; openssh-client: workspace
# preparation clones/fetches private repos over git+SSH (agents/workspace_manager),
# so a containerized node with no ambient ssh binary cannot launch a session that
# needs a private repo without it. sqv: verifies commit signatures against the
# organization's registered key (tools/dashboard/commit_verify.py); apt already
# depends on it, listed so the verifier does not rest on that.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git sqlite3 curl openssl ca-certificates tmux openssh-client gosu sqv \
    && rm -rf /var/lib/apt/lists/*

# The dashboard runs as a non-root "autonomy" user (uid 1000) that MATCHES the
# uid the session agents run as — so every worktree, artifact, and clone the
# dashboard prepares is already owned by the identity the session needs, exactly
# like a dev box where dashboard and agent are the same user. The container still
# STARTS as root (the entrypoint migrates the data volume and fixes ownership),
# then drops to this user via gosu before serving. A single uid removes the whole
# class of root-vs-agent permission failures; a shared group would not (it needs
# perfect group perms on every file forever).
RUN groupadd -g 1000 autonomy \
    && useradd -u 1000 -g 1000 -m -s /bin/bash autonomy

# docker CLI (client only): a containerized node shells out to `docker` against
# the host socket (provided via a compose override) to inspect its OWN mount
# topology (agents/mount_plan.discover_topology) and to run session containers
# (agents/session_launcher). The daemon is the host's; only the client belongs
# in the image. Pinned + mirror-overridable, same pattern as the tailwind binary.
ARG DOCKER_CLI_VERSION=29.7.2
ARG DOCKER_CLI_URL=https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_CLI_VERSION}.tgz
RUN curl -fsSL "$DOCKER_CLI_URL" -o /tmp/docker.tgz \
    && tar -xzf /tmp/docker.tgz --strip-components=1 -C /usr/local/bin docker/docker \
    && rm -f /tmp/docker.tgz \
    && docker --version

# Compose CLI plugin: the node-level gateway supervisor controls the one
# profile-gated service through the host Docker socket.  The static Docker CLI
# above does not bundle Compose, so bake the matching x86_64 plugin into the
# system-wide discovery directory.  Version 5.5.0 is built against Docker CLI
# 29.7.2 (the exact client pin above); the release asset is checksum-pinned so
# image rebuilds never download mutable tooling.
ARG DOCKER_COMPOSE_VERSION=5.5.0
ARG DOCKER_COMPOSE_SHA256=c57ab918abd5b05ca7e7d0f275875dd1330a695074f309dc9eab1b49efafcd4b
ARG DOCKER_COMPOSE_URL=https://github.com/docker/compose/releases/download/v${DOCKER_COMPOSE_VERSION}/docker-compose-linux-x86_64
RUN install -d -m 0755 /usr/local/lib/docker/cli-plugins \
    && curl -fsSL "$DOCKER_COMPOSE_URL" -o /tmp/docker-compose \
    && echo "$DOCKER_COMPOSE_SHA256  /tmp/docker-compose" | sha256sum -c - \
    && install -m 0755 /tmp/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose \
    && rm -f /tmp/docker-compose \
    && docker compose version | grep -F "v${DOCKER_COMPOSE_VERSION}"

# bd (beads) CLI — the dashboard shells out to it for the graph bead API path,
# so a node without bd fails server-side with `bd: command not found` the moment
# that path runs (not a stale-version mismatch — an outright absence). Fetched +
# checksum-pinned from the release, same shape as agents/Dockerfile.
ARG BD_VERSION=1.2.2
ARG BD_SHA256=8140098a51d3b81d5548d1c5e6db1a2d9930e5d141efe2a4bff7d079c4d321e8
RUN curl -fsSL -o /tmp/bd.tgz \
      "https://github.com/gastownhall/beads/releases/download/v${BD_VERSION}/beads_${BD_VERSION}_linux_amd64.tar.gz" \
    && echo "${BD_SHA256}  /tmp/bd.tgz" | sha256sum -c - \
    && tar xzf /tmp/bd.tgz -C /tmp bd \
    && install -m 0755 /tmp/bd /usr/local/bin/bd \
    && rm -f /tmp/bd.tgz /tmp/bd

# GitHub CLI: the dashboard runs gh itself, with the member's own token from
# the vault, for pull-request tracking and for the gh commands sessions forward
# to it (agents/capabilities/github/service.py, tools/dashboard/gh_broker.py;
# sessions hold no GitHub credential, auto-kg2vc). Fetched + checksum-pinned
# from the release, same shape as bd below.
ARG GH_VERSION=2.103.2
ARG GH_SHA256=62ccf747115ddc61237efffdde66a3c8f70ba249433dc64f70801089b59c59c8
RUN curl -fsSL -o /tmp/gh.tgz \
      "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz" \
    && echo "${GH_SHA256}  /tmp/gh.tgz" | sha256sum -c - \
    && tar xzf /tmp/gh.tgz -C /tmp "gh_${GH_VERSION}_linux_amd64/bin/gh" \
    && install -m 0755 "/tmp/gh_${GH_VERSION}_linux_amd64/bin/gh" /usr/local/bin/gh \
    && rm -rf /tmp/gh.tgz "/tmp/gh_${GH_VERSION}_linux_amd64" \
    && gh --version | grep -F "gh version ${GH_VERSION}"

# dolt (required by bd — beads is Dolt-backed) — fetched + checksum-pinned.
ARG DOLT_VERSION=2.3.0
ARG DOLT_SHA256=f702aa9fc4246b076e6e255f5bb6eb6f0a120962ab8895dda9e77a0a77cfe10d
RUN curl -fsSL -o /tmp/dolt.tgz \
      "https://github.com/dolthub/dolt/releases/download/v${DOLT_VERSION}/dolt-linux-amd64.tar.gz" \
    && echo "${DOLT_SHA256}  /tmp/dolt.tgz" | sha256sum -c - \
    && tar xzf /tmp/dolt.tgz -C /tmp dolt-linux-amd64/bin/dolt \
    && install -m 0755 /tmp/dolt-linux-amd64/bin/dolt /usr/local/bin/dolt \
    && rm -rf /tmp/dolt.tgz /tmp/dolt-linux-amd64

# ── desync (org-shared folders) — fetched + checksum-pinned. The host
#    verifies and applies every commit's candidate, and builds and applies
#    deltas for other machines (graph://0fba493b-78d component 3; folder
#    service). Version and checksum must match
#    tools/network/folderkit/desync.py (VERSION, RELEASE_SHA256) and
#    agents/Dockerfile: holders produce identical bytes only on one version.
ARG DESYNC_VERSION=1.1.5
ARG DESYNC_SHA256=19da8689aff8e85b90c5cafd5999087e390bc5b12982a8a9cea79c9c72c8a412
RUN curl -fsSL -o /tmp/desync.tgz \
      "https://github.com/folbricht/desync/releases/download/v${DESYNC_VERSION}/desync_${DESYNC_VERSION}_linux_amd64.tar.gz" \
    && echo "${DESYNC_SHA256}  /tmp/desync.tgz" | sha256sum -c - \
    && tar xzf /tmp/desync.tgz -C /tmp desync \
    && install -m 0755 /tmp/desync /usr/local/bin/desync \
    && rm -f /tmp/desync.tgz /tmp/desync

WORKDIR /app

# Python deps first — cache layer survives source edits.
COPY deploy/requirements.txt deploy/requirements.webrtc.txt /app/deploy/
# A C toolchain only for this step, so pip can build raptorq from source on
# a free-threaded base (raptorq ships abi3 wheels only, which a free-threaded
# interpreter cannot use); removed again in the same layer. On a GIL base the
# wheel is used and the toolchain is idle.
# WEBRTC=0 leaves deploy/requirements.webrtc.txt out: a published image must not
# carry av (see that file).
ARG WEBRTC=1
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && pip install --no-cache-dir -r /app/deploy/requirements.txt \
    && if [ "$WEBRTC" = 1 ] && python3 -c "import sys; sys.exit(0 if getattr(sys, '_is_gil_enabled', lambda: True)() else 1)"; then \
        pip install --no-cache-dir -r /app/deploy/requirements.webrtc.txt; \
    fi \
    && apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/*

# The tailwind binary the entrypoint's --watch needs at runtime; reuse the one
# the builder already fetched instead of downloading it again.
COPY --from=appsrc /usr/local/bin/tailwindcss /usr/local/bin/tailwindcss

# The assembled source tree: code + /app/VERSION + built CSS + .git (remote
# stripped in the builder stage). Owned by autonomy AT BUILD TIME (--chown) so
# the autonomy-code volume it seeds is already uid-1000-owned. The server,
# tailwind --watch, __pycache__, and the /workspace/repo git clone all run as
# autonomy — baking ownership here means the entrypoint never has to chown the
# code volume at runtime. (--chown copies + owns in one layer, no bloat.)
COPY --chown=autonomy:autonomy --from=appsrc /app /app

# graph CLI convenience wrapper (same shape as the agent images).
RUN printf '#!/bin/sh\nexec python3 -m tools.graph "$@"\n' > /usr/local/bin/graph \
    && chmod +x /usr/local/bin/graph \
    && chmod +x /app/deploy/entrypoint.sh \
    && chown autonomy:autonomy /app \
    # /app/data is NOT copied in: .dockerignore excludes data/ from the build
    # context, so COPY --chown never creates it and the VOLUME below would
    # create it as ROOT. That root-owned directory becomes part of the code
    # volume's seed, where the entrypoint's runtime chown can never reach it —
    # by then the data volume is mounted over it. The visible symptom is that
    # `git pull` on a node fails with "cannot create directory at
    # 'data/uploads': Permission denied", because the repo tracks
    # data/uploads/.gitkeep (see .gitignore: it materializes the bind's mount
    # point inside the read-only session checkout, auto-j3oj3). Create it owned
    # by autonomy here, before VOLUME, and the whole chain resolves.
    && mkdir -p /app/data \
    && chown autonomy:autonomy /app/data

# Persistent state: per-org DBs (identity + credential Settings — the
# secret store), graph.db, auth.db, TLS keypair. Its own volume, mounted at
# /app/data over the code volume. (The code volume is declared in compose, not
# here: a Dockerfile VOLUME /app would force an anonymous volume on every plain
# `docker run` and freeze image code behind it — the compose named volume is
# the deliberate, operator-controlled seat for it.)
VOLUME /app/data

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsk https://127.0.0.1:8080/api/ping || curl -fs http://127.0.0.1:8080/api/ping || exit 1

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
# Default command: serve the dashboard. The dispatcher service (docker-compose.yml)
# overrides this to run deploy/dispatch.sh instead, reusing the same entrypoint
# setup (docker-group grant, ramfs/keycache provisioning, ownership fixes).
CMD ["sh", "/app/deploy/serve.sh"]

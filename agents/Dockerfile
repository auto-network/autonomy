# Autonomy Agent Container
# Bakes in all tools so agents start in <5s with zero downloads.
# Includes bd, graph, claude, codex, grok (xAI Grok Build), agent-browser (headless Chrome), and tmux.
#
# Build:  docker build -t autonomy-session agents/
# Run:    see agents/launch.sh

FROM ubuntu:24.04
# On every step's container too, so that remove.sh knows one a cut-off build left.
LABEL autonomy.recipe=session

# Avoid interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# System packages: Python 3.12 (ships with 24.04), git, sqlite3, tmux,
# plus Chrome shared-library dependencies (24 libs from ldd).
# Node deliberately NOT from the Ubuntu archive — see the NodeSource block.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip git sqlite3 ca-certificates curl rsync \
        openssh-client gnupg \
        gh \
        jq \
        tmux \
        libglib2.0-0 libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 \
        libxfixes3 libxrandr2 libxkbcommon0 libgbm1 libcairo2 libpango-1.0-0 \
        libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0 libdbus-1-3 libcups2 \
        libnss3 libnspr4 libasound2t64 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --break-system-packages --no-cache-dir pytest pytest-xdist pyyaml python-gnupg cryptography "pydantic>=2,<3"

# ── Node 22 from NodeSource (auto-p7pt9; npm ships inside the package) ──
# Ubuntu 24.04's archive Node is 18, which refuses require() of the
# dashboard's ESM static/js modules — every Presence/Schema JS test times
# out (~40% of the dashboard suite's wall time) instead of reporting.
# Node >= 22 is the ruled floor for autonomy-developer sessions, and 22
# supports require(esm) natively. The version assertion makes a silent
# regression to the archive package unbuildable.
RUN install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key \
         | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" \
         > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && node --version | grep -q "^v22\." \
    && npm --version > /dev/null

# ── bd CLI (beads) — fetched + checksum-pinned so the image builds from a
#    clean clone with nothing hand-fed (was: COPY bin/bd from the operator host).
ARG BD_VERSION=1.2.2
ARG BD_SHA256_AMD64=8140098a51d3b81d5548d1c5e6db1a2d9930e5d141efe2a4bff7d079c4d321e8
ARG BD_SHA256_ARM64=501f38a1070d4b9b3b6261a86a3c92c4a52366869021560430a4bb0036afd83a
RUN arch="$(dpkg --print-architecture)" \
    && case "$arch" in \
        amd64) sha="$BD_SHA256_AMD64" ;; \
        arm64) sha="$BD_SHA256_ARM64" ;; \
        *) echo "no pinned bd for $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/bd.tgz \
      "https://github.com/gastownhall/beads/releases/download/v${BD_VERSION}/beads_${BD_VERSION}_linux_${arch}.tar.gz" \
    && echo "$sha  /tmp/bd.tgz" | sha256sum -c - \
    && tar xzf /tmp/bd.tgz -C /tmp bd \
    && install -m 0755 /tmp/bd /usr/local/bin/bd \
    && rm -f /tmp/bd.tgz /tmp/bd

# ── dolt (required by bd) — fetched + checksum-pinned ──
ARG DOLT_VERSION=2.3.0
ARG DOLT_SHA256_AMD64=f702aa9fc4246b076e6e255f5bb6eb6f0a120962ab8895dda9e77a0a77cfe10d
ARG DOLT_SHA256_ARM64=260b1e3bd705a7e938848147fdc7eac516b8026b5d20ddb207ff6361b885ebd1
RUN arch="$(dpkg --print-architecture)" \
    && case "$arch" in \
        amd64) sha="$DOLT_SHA256_AMD64" ;; \
        arm64) sha="$DOLT_SHA256_ARM64" ;; \
        *) echo "no pinned dolt for $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/dolt.tgz \
      "https://github.com/dolthub/dolt/releases/download/v${DOLT_VERSION}/dolt-linux-${arch}.tar.gz" \
    && echo "$sha  /tmp/dolt.tgz" | sha256sum -c - \
    && tar xzf /tmp/dolt.tgz -C /tmp "dolt-linux-${arch}/bin/dolt" \
    && install -m 0755 "/tmp/dolt-linux-${arch}/bin/dolt" /usr/local/bin/dolt \
    && rm -rf /tmp/dolt.tgz "/tmp/dolt-linux-${arch}"

# ── desync (org-shared folders) — fetched + checksum-pinned. A commit's
#    candidate delta is built in the session (graph://0fba493b-78d v19
#    component 3). Version and checksum must match
#    tools/network/folderkit/desync.py (VERSION, RELEASE_SHA256).
ARG DESYNC_VERSION=1.1.5
ARG DESYNC_SHA256_AMD64=19da8689aff8e85b90c5cafd5999087e390bc5b12982a8a9cea79c9c72c8a412
ARG DESYNC_SHA256_ARM64=e11e922c24d3232144d68c74a9d62ebd057533ec7d6c082dcb1c68337b2fe8b2
RUN arch="$(dpkg --print-architecture)" \
    && case "$arch" in \
        amd64) sha="$DESYNC_SHA256_AMD64" ;; \
        arm64) sha="$DESYNC_SHA256_ARM64" ;; \
        *) echo "no pinned desync for $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/desync.tgz \
      "https://github.com/folbricht/desync/releases/download/v${DESYNC_VERSION}/desync_${DESYNC_VERSION}_linux_${arch}.tar.gz" \
    && echo "$sha  /tmp/desync.tgz" | sha256sum -c - \
    && tar xzf /tmp/desync.tgz -C /tmp desync \
    && install -m 0755 /tmp/desync /usr/local/bin/desync \
    && rm -f /tmp/desync.tgz /tmp/desync

# ── Claude Code CLI — official published installer, pinned HERE: one version
#    for every machine's images (`bash -s -- <version>`). Bump it deliberately;
#    the change rebuilds exactly this layer everywhere. Never "latest": an
#    unchanged command line lets Docker serve the cached install forever (the
#    image sat on 2.1.237 through two "rebuilds", 2026-09-06), and it made
#    each machine's harness whatever was latest when IT last built (SJC-2 on
#    2.1.233 while the workspace model needed >= 2.1.251, 2026-09-29).
#    CLAUDE_VERSION in build.sh's environment overrides it for one build.
ARG CLAUDE_VERSION=2.1.355
RUN curl -fsSL https://claude.ai/install.sh | bash -s -- "${CLAUDE_VERSION}" \
    && ( install -m 0755 "$(readlink -f /root/.local/bin/claude)" /usr/local/bin/claude \
         || ln -sf /root/.local/bin/claude /usr/local/bin/claude ) \
    && [ "$(/usr/local/bin/claude --version | awk '{print $1}')" = "${CLAUDE_VERSION}" ]

# Commit-signing shim (git gpg.program). Worktree setup points gpg.program
# here when a workspace's policy requires a GPG signature; needs python3 + curl
# (both present above).
COPY commit_sign_shim.sh /usr/local/bin/commit-sign-shim
RUN chmod +x /usr/local/bin/commit-sign-shim

# ── graph CLI wrapper (resolves tools.graph via runtime repo mount) ──
# The repo is bind-mounted at /workspace/repo by session_launcher, so there is
# no need to bake a second copy of tools/graph/ into the image — see
# graph://af0deb88-d86 for the baked-subtree anti-pattern.
# Pinned interpreter: a workspace image that puts a venv python3 first on
# PATH must not capture the platform CLI (broke ai-recon 2026-08-28).
RUN echo '#!/usr/bin/env bash\nexec /usr/bin/python3 -m tools.graph "$@"' > /usr/local/bin/graph \
    && chmod +x /usr/local/bin/graph

# Point PYTHONPATH at the runtime mount so `tools.graph` and `agents` both resolve.
ENV PYTHONPATH=/workspace/repo

# ── Workspace ──
WORKDIR /workspace

# Point bd at the mounted beads directory and codex at its container-local home.
ENV BEADS_DIR=/data/.beads
ENV CODEX_HOME=/home/agent/.codex
ENV GROK_HOME=/home/agent/.grok

# Capability command shims: the launcher bind-mounts per-session shims at this
# path (session_launcher.CAPABILITY_BIN_DIR) — on PATH so enabled capability
# commands (jira-read, mermaid-share, …) are directly invocable.
ENV PATH="/etc/autonomy/cap-bin:${PATH}"

# Verify tools are available
RUN bd --help > /dev/null 2>&1 || echo "WARN: bd not functional (expected if cross-arch)" \
    && dolt version > /dev/null 2>&1 || echo "WARN: dolt not functional" \
    && graph --help > /dev/null 2>&1 || echo "WARN: graph not functional" \
    && claude --version > /dev/null 2>&1 || echo "WARN: claude not functional" \
    && node --version > /dev/null 2>&1 || echo "WARN: node not functional"

# Agent runs as non-root.
# Claude Code compacts at the full 1M window (operator direction, 2026-12-22).
# Since 2.1.334, the vendor's `auto` window on native-1M models is 400K, so
# sessions compacted at about 367K. Turning auto-compaction off (2026-12-09)
# fixed that the wrong way: full sessions then stopped at "Context limit
# reached". autoCompactWindow=1000000 restores compaction at about 967K for
# every model (capped at each model's own window). Idle compaction stays off
# (operator direction, 2026-10-30: it wiped context while a session sat idle).
# The precompute flag stays off: only the after-turn background summary reads
# it. Manual /compact still works.
RUN userdel -r ubuntu 2>/dev/null; useradd -m -s /bin/bash -u 1000 agent \
    && mkdir -p /home/agent/.claude /home/agent/.codex /home/agent/.grok /home/agent/.agents /home/agent/.local/bin \
    # claude is COPYed to /usr/local/bin (above), but .claude.json declares
    # installMethod=native, so Claude Code's startup self-check (/doctor) looks
    # for the binary at ~/.local/bin/claude and prints a "missing or broken"
    # setup warning when it's absent. Symlink it so the native-install path
    # resolves and the boot warning goes away.
    && ln -sf /usr/local/bin/claude /home/agent/.local/bin/claude \
    # Trust covers subfolders, so the /workspace entry spares every workspace
    # (e.g. /workspace/widgets_ng) Claude Code's folder-trust prompt, which
    # cost 2 s per launch. GitHub's published host keys (api.github.com/meta,
    # matched against a live scan 2026-10-04) are baked into known_hosts.
    && mkdir -p /home/agent/.ssh && chmod 700 /home/agent/.ssh \
    && printf '%s\n' \
       'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' \
       'github.com ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg=' \
       'github.com ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCj7ndNxQowgcQnjshcLrqPEiiphnt+VTTvDP6mHBL9j1aNUkY4Ue1gvwnGLVlOhGeYrnZaMgRK6+PKCUXaDbC7qtbW8gIkhL7aGCsOr/C56SJMy/BCZfxd1nWzAOxSDPgVsmerOBYfNqltV9/hWCqBywINIR+5dIg6JTJ72pcEpEjcYgXkE2YEFXV1JHnsKgbLWNlhScqb2UmyRkQyytRLtL+38TGxkxCflmO+5Z8CSSNY7GidjMIZ7Q4zMjA2n1nGrlTDkzwDCsw+wqFPGQA179cnfGWOWRVruj16z6XyvxvjJwbz0wQZ75XK5tKSb7FNyeIEs4TT4jk+S4dhPeAUC5y+bDYirYgM4GC7uEnztnZyaVWQ7B381AK4Qdrwt51ZqExKbQpTUNn+EjqoTwvqNj4kqx5QUCI0ThS/YkOxJCXmPUWZbhjpCg56i+2aB6CmK2JGhn57K5mj0MNdBXA4/WnwH6XoPWJzK5Nyu2zB3nAZp+S5hpQs+p1vN1/wsjk=' \
       > /home/agent/.ssh/known_hosts && chmod 644 /home/agent/.ssh/known_hosts \
    && echo '{"numStartups":1,"hasCompletedOnboarding":true,"hasSeenTasksHint":true,"hasSeenStashHint":true,"remoteDialogSeen":true,"resumeReturnDismissed":true,"installMethod":"native","autoUpdates":false,"projects":{"/workspace":{"hasTrustDialogAccepted":true,"effortCalloutV2Dismissed":true},"/workspace/repo":{"hasTrustDialogAccepted":true,"effortCalloutV2Dismissed":true}}}' \
       > /home/agent/.claude.json \
    && echo '{"skipDangerousModePermissionPrompt":true,"autoCompactEnabled":true,"autoCompactWindow":1000000,"precomputeCompactionEnabled":false,"idleCompaction":false,"effortLevel":"high","disableArtifact":true,"permissions":{"deny":["AskUserQuestion","ExitPlanMode","Artifact","SendFeedback"]}}' \
       > /home/agent/.claude/settings.json \
    && chown -R agent:agent /home/agent/.claude /home/agent/.codex /home/agent/.grok /home/agent/.agents /home/agent/.claude.json /home/agent/.local /home/agent/.ssh

# ── Codex CLI + agent-browser (needs node + agent user to exist) ──
# Codex is an npm package plus platform-specific optional dependency, not a
# standalone host ELF like Claude, so install it inside the image directly.
ARG CODEX_VERSION=0.179.0
# jsdom: a DOM-in-Node implementation used by the dashboard's browser-free
# (Category B) UI tests — those that assert data->render->interact->DOM state
# without a real browser or layout engine. Installed globally alongside the
# other CLIs; NODE_PATH below lets test node scripts `require('jsdom')` from
# anywhere. Layout/positioning tests (getBoundingClientRect) still need a real
# browser and stay on agent-browser.
RUN npm install -g "@openai/codex@${CODEX_VERSION}" agent-browser jsdom \
    && su agent -c "agent-browser install"
# Resolve globally-installed node modules (jsdom) from standalone test scripts.
ENV NODE_PATH=/usr/lib/node_modules

# ── Grok Build (xAI) ──
# The npm package is a thin wrapper: its postinstall decompresses the real
# binary into $GROK_HOME/bin and the `grok` shim re-resolves it on every run.
# Install with GROK_HOME pointed at /opt/grok so the ELF lives in the image,
# then point /usr/bin/grok straight at it — the runtime GROK_HOME
# (/home/agent/.grok, above) holds only session state, and a container never
# re-extracts 165 MB at start. autonomy-grok-auth is the external auth
# provider gateway sessions sign in through (agents/grok_auth_shim.sh).
ARG GROK_VERSION=1.0.117
RUN GROK_HOME=/opt/grok npm install -g "@xai-official/grok@${GROK_VERSION}" \
    && test -x "/opt/grok/bin/grok-${GROK_VERSION}" \
    && ln -sf "/opt/grok/bin/grok-${GROK_VERSION}" /usr/bin/grok
COPY grok_auth_shim.sh /usr/local/bin/autonomy-grok-auth
RUN chmod 0755 /usr/local/bin/autonomy-grok-auth

# The harness versions this image was built with, recorded on the image
# itself. CODEX_VERSION / GROK_VERSION are the same variables that installed
# the binaries above, so the labels cannot disagree with what is installed.
# CLAUDE_VERSION is declared above the installer step (it pins what gets
# installed) and re-declared here so the label sees it. The launcher reads
# these with `docker image inspect` and stamps them into each session's
# .session_meta.json, so a reader that starts mid-log never has to guess
# which record format the session writes.
ARG CLAUDE_VERSION
LABEL codex.version=$CODEX_VERSION claude.version=$CLAUDE_VERSION grok.version=$GROK_VERSION

# ── autonomy/mermaid capability dependencies (diagram contract) ──
# The capability's code is mounted from the host at
# /opt/autonomy/capabilities/autonomy-mermaid; its imports resolve by walking
# up to /opt/node_modules, so a workspace renders diagrams with no per-host
# npm step. Interim until the capability dependency design lands; pinned
# within the package's own ranges (package.json). The browser is
# agent-browser's Chromium, so puppeteer downloads none.
ARG MERMAID_VERSION=11.17.2
ARG PUPPETEER_CORE_VERSION=23.11.1
RUN PUPPETEER_SKIP_DOWNLOAD=1 PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=1 \
    npm install --prefix /opt --omit=optional --no-save \
      "mermaid@${MERMAID_VERSION}" "puppeteer-core@${PUPPETEER_CORE_VERSION}" \
    && test -f /opt/node_modules/mermaid/dist/mermaid.min.js \
    && test -d /opt/node_modules/puppeteer-core

# ── Pre-configure agent-browser for container use ──
RUN mkdir -p /home/agent/.agent-browser \
    && echo '{"colorScheme":"dark","screenshotFormat":"png","screenshotDir":"/tmp/screenshots","args":"--no-sandbox,--disable-dev-shm-usage"}' \
       > /home/agent/.agent-browser/config.json \
    && chown -R agent:agent /home/agent/.agent-browser
# By itself Chrome asks Google for updates, components, its search page and the
# time, and may report its use. Its own policies end that; Safe Browsing stays
# as it is. agent-browser reads a page of Google's to see whether this Chrome is
# old, which only a new image could change.
RUN install -d /etc/opt/chrome_for_testing/policies/managed \
    && echo '{ \
        "MetricsReportingEnabled": false, "UrlKeyedAnonymizedDataCollectionEnabled": false, "ComponentUpdatesEnabled": false, \
        "BackgroundModeEnabled": false, "BrowserSignin": 0, "SyncDisabled": true, \
        "NetworkPredictionOptions": 2, "SearchSuggestEnabled": false, "AlternateErrorPagesEnabled": false, \
        "SpellCheckServiceEnabled": false, "TranslateEnabled": false, "PromotionsEnabled": false, \
        "DomainReliabilityAllowed": false, "ChromeVariations": 1, "NewTabPageLocation": "about:blank", \
        "BrowserNetworkTimeQueriesEnabled": false, "DefaultSearchProviderEnabled": false \
        }' > /etc/opt/chrome_for_testing/policies/managed/autonomy.json \
    && python3 -m json.tool /etc/opt/chrome_for_testing/policies/managed/autonomy.json > /dev/null
ENV AGENT_BROWSER_NO_VERSION_CHECK=1
# A browser nobody has talked to for 15 minutes closes itself: the upstream
# daemon honours this and exits, taking Chrome (~1.2 GB RSS, 2 inotify
# instances per browser) with it. Sessions that forgot `close` used to leave
# Chrome running for days; 17 of them in one session pushed the host over
# fs.inotify.max_user_instances and silenced session tailing dashboard-wide
# (graph://cbcafe6f-e1b).
ENV AGENT_BROWSER_IDLE_TIMEOUT_MS=900000
# The shim sits ahead of /usr/bin/agent-browser on PATH: it refuses a second
# browser unless asked (`open --new` / `open --replace`), watches each daemon
# and tells the session when its browser was reaped, and adds `ps` / `reap`.
COPY agent_browser_shim.sh /usr/local/bin/agent-browser
RUN chmod 0755 /usr/local/bin/agent-browser

RUN codex --version > /dev/null 2>&1 || echo "WARN: codex not functional" \
    && grok --version > /dev/null 2>&1 || echo "WARN: grok not functional" \
    && agent-browser --version > /dev/null 2>&1 || echo "WARN: agent-browser not functional"

# bd, gh and dolt send their makers what commands are run unless told not to.
ENV BD_DISABLE_METRICS=1 GH_TELEMETRY=false DOLT_DISABLE_EVENT_FLUSH=1
# npm asks its registry for a newer npm at almost every command.
ENV NPM_CONFIG_UPDATE_NOTIFIER=false

# Every program fetched above is for this image's own processor: under a
# translation a wrong one may answer here and fail on somebody's machine.
RUN own="$(od -An -tu2 -j18 -N2 /bin/sh)"; for program in bd dolt desync; do \
        [ "$(od -An -tu2 -j18 -N2 "$(command -v "$program")")" = "$own" ] \
            || { echo "$program is not for this image's processor" >&2; exit 1; }; \
    done

COPY session-entrypoint.sh /usr/local/bin/autonomy-entrypoint.sh
RUN chmod +x /usr/local/bin/autonomy-entrypoint.sh

USER agent

# The one session entrypoint (same as every session image): runs a mounted
# /startup.sh, writes the setup markers, then execs the launcher's command.
ENTRYPOINT ["/usr/local/bin/autonomy-entrypoint.sh"]

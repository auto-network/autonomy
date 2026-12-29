#!/usr/bin/env bash
# Build the autonomy-session container images (base + dashboard).
# Assembles a small build context, then builds; nothing comes from this host.
#
# Usage: ./agents/build.sh [--no-cache] [--pull] [--core-only] [--from-settings]
#                          [--limit=ARG]... [--pause=SECONDS]
#
# --limit=ARG hands ARG to every docker build, --pause waits between two of
# them: how the dashboard keeps its own builds small (agents/image_builder.py).
#
# --from-settings skips the base family entirely and builds the
# per-workspace <org>/<workspace-id> images from their
# autonomy.workspace.provision rows (agents/image_builder.py) — the
# manual path behind the dashboard's build worker. Another member's recipe is
# built when somebody starts the workspace, or by its name:
# python -m agents.image_builder --org ORG --workspace ID
#
# Always builds both autonomy-session (base) and autonomy-session-platform
# (base + Python deps). Docker layer cache makes repeat builds near-instant
# when nothing has changed.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
BUILD_DIR="$SCRIPT_DIR/.build"

# Parse flags
NO_CACHE=""
PULL=""
BUILD_PROJECTS=1
LIMITS=()
PAUSE=0
for arg in "$@"; do
    case "$arg" in
        --no-cache) NO_CACHE="--no-cache" ;;
        --pull) PULL="--pull" ;;
        --core-only) BUILD_PROJECTS=0 ;;
        --limit=*) LIMITS+=("${arg#--limit=}") ;;
        --pause=*) PAUSE="${arg#--pause=}" ;;
        --from-settings)
            exec "$REPO_ROOT/.venv/bin/python" -m agents.image_builder ;;
        *) echo "Unknown flag: $arg"; exit 1 ;;
    esac
done

# The Dockerfiles fetch bd, dolt and Claude themselves, checksum-pinned, so
# nothing is staged from this host (auto-2v6ay.5). The image's Claude version
# is the Dockerfile's pinned ARG default -- one version for every machine --
# unless CLAUDE_VERSION is set in the environment to override it. It is never
# read off a `claude` binary on the builder's PATH: Claude runs in containers,
# so that pinned whatever shell happened to run the build (Home's host
# terminal: its container's version; SJC-2: none, so "latest"), and machines
# drifted apart (2026-09-29).
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR"

# AUTONOMY_IMAGE_SOURCE (a release input, deploy/publish-images.sh): the
# repository URL stamped as org.opencontainers.image.source, which is what
# GHCR reads to attach a package to its repository (and to inherit the
# repository's visibility for a first-time package).
SOURCE_LABEL=()
if [[ -n "${AUTONOMY_IMAGE_SOURCE:-}" ]]; then
    SOURCE_LABEL=(--label "org.opencontainers.image.source=${AUTONOMY_IMAGE_SOURCE}")
fi

# What an image is built from, as a label: a machine that is given the images
# (a signed release, an earlier installation) knows them as current without
# building them itself. Each image names its own inputs, so a change of one
# variant leaves the others' ids alone; another Claude version than the pinned
# one is named too, and matches no machine's files. image_builder.image_inputs reads it
# the same way (a test holds the two together).
built_from() {  # built_from <file under agents/>...
    local file sum=sha256sum
    command -v sha256sum >/dev/null || sum="shasum -a 256"
    for file in Dockerfile session-entrypoint.sh commit_sign_shim.sh grok_auth_shim.sh agent_browser_shim.sh "$@"; do
        printf 'agents/%s\0' "$file"
        cat "$SCRIPT_DIR/$file"
        printf '\0'
    done | { cat; printf '%s' "${CLAUDE_VERSION:-}"; } | $sum | cut -d' ' -f1
}

echo "==> Building docker image..."
cd "$BUILD_DIR"

mkdir -p context

# Copy Dockerfiles and any sibling files they COPY (e.g. session-entrypoint.sh).
cp "$SCRIPT_DIR/Dockerfile" context/
cp "$SCRIPT_DIR/session-entrypoint.sh" context/
cp "$SCRIPT_DIR/commit_sign_shim.sh" context/
cp "$SCRIPT_DIR/grok_auth_shim.sh" context/
cp "$SCRIPT_DIR/agent_browser_shim.sh" context/

CLAUDE_ARG=()
if [[ -n "${CLAUDE_VERSION:-}" ]]; then
    CLAUDE_ARG=(--build-arg "CLAUDE_VERSION=${CLAUDE_VERSION}")
fi
docker build "${LIMITS[@]}" $NO_CACHE $PULL "${SOURCE_LABEL[@]}" "${CLAUDE_ARG[@]}" \
    --label "autonomy.built-from=$(built_from)" \
    -t autonomy-session context/
echo "==> Done. Image: autonomy-session"
docker images autonomy-session --format "  Size: {{.Size}}"

# ── Dashboard variant (adds Python deps for API contract tests) ──
# Always built: api_session_create launches autonomy-session-platform for
# terminal-container sessions. When the base is unchanged, this is a cached
# no-op; otherwise it's one thin pip-install layer on top of the base.
sleep "$PAUSE"
echo ""
echo "==> Building dashboard variant (Python deps layered on base)..."
# No --pull: these variants build FROM the local autonomy-session just built.
docker build "${LIMITS[@]}" $NO_CACHE "${SOURCE_LABEL[@]}" --label "autonomy.built-from=$(built_from Dockerfile.platform)" \
    -f "$SCRIPT_DIR/Dockerfile.platform" -t autonomy-session-platform context/
echo "==> Done. Image: autonomy-session-platform"
docker images autonomy-session-platform --format "  Size: {{.Size}}"

# ── Host terminal variant ─────────────────────────────────────────
# The operator's in-node host terminal: base + docker CLI and compose plugin
# against the host socket (graph://89d3c8df-544 §2).
sleep "$PAUSE"
echo ""
echo "==> Building host-terminal variant (docker CLI + compose plugin)..."
docker build "${LIMITS[@]}" $NO_CACHE "${SOURCE_LABEL[@]}" --label "autonomy.built-from=$(built_from Dockerfile.host-terminal)" \
    -f "$SCRIPT_DIR/Dockerfile.host-terminal" -t autonomy-host-terminal context/
echo "==> Done. Image: autonomy-host-terminal"
docker images autonomy-host-terminal --format "  Size: {{.Size}}"

# ── DinD intermediate variant ─────────────────────────────────────
# Adds Docker CE + the shared startup-wrapper entrypoint. Project images
# that need Docker-in-Docker (enterprise, widgets-ng) extend this.
sleep "$PAUSE"
echo ""
echo "==> Building dind variant (Docker CE + entrypoint wrapper)..."
docker build "${LIMITS[@]}" $NO_CACHE "${SOURCE_LABEL[@]}" --label "autonomy.built-from=$(built_from Dockerfile.dind)" \
    -f "$SCRIPT_DIR/Dockerfile.dind" -t autonomy-session-dind context/
echo "==> Done. Image: autonomy-session-dind"
docker images autonomy-session-dind --format "  Size: {{.Size}}"

# ── Per-project images (auto-discovered) ──────────────────────────
# Each agents/projects/<name>/Dockerfile becomes autonomy-session-<name>.
# Adding a new project image = drop a Dockerfile into agents/projects/<name>/
# and re-run this script. Build context is the agents/ directory so
# projects can reference files under agents/projects/<name>/ directly.
echo ""
echo "==> Building per-project images..."
PROJECTS_DIR="$SCRIPT_DIR/projects"
if (( BUILD_PROJECTS == 0 )); then
    echo "  (--core-only: skipping per-project images)"
elif [[ -d "$PROJECTS_DIR" ]]; then
    # Make agents/projects/ visible inside the shared build context so
    # per-project COPY lines and sibling files (startup.sh, CLAUDE.md)
    # resolve from the same context root.
    cp -r "$PROJECTS_DIR" context/projects
    shopt -s nullglob
    for dockerfile in "$PROJECTS_DIR"/*/Dockerfile; do
        project_dir="$(dirname "$dockerfile")"
        project_name="$(basename "$project_dir")"
        image_tag="session-$project_name"
        echo ""
        echo "==> Building $image_tag (from $dockerfile)..."
        docker build "${LIMITS[@]}" $NO_CACHE "${SOURCE_LABEL[@]}" \
            -f "context/projects/$project_name/Dockerfile" \
            -t "$image_tag" \
            context/
        echo "==> Done. Image: $image_tag"
        docker images "$image_tag" --format "  Size: {{.Size}}"
    done
    shopt -u nullglob
else
    echo "  (no agents/projects/ directory — skipping per-project builds)"
fi

echo "==> Cleanup..."
rm -rf "$BUILD_DIR"

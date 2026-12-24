#!/usr/bin/env bash
# Build, publish, and digest-pin the images Autonomy publishes: the node and
# the Service gateway, for this machine's processor, or for the one
# AUTONOMY_PLATFORM names (linux/arm64): under emulation, several times slower.
# A release for two is built once for each and joined: deploy/join-images.sh.
#
# The session images are not published. They contain programs whose makers do
# not let others pass them on (Claude Code, Google Chrome), so every machine
# builds them itself, with each maker's own installer, from the code in the
# signed node image: agents/build.sh, run by the dashboard on its first start
# (agents/image_builder.py).
#
# Registry credentials are deliberately outside this script: authenticate with
# `docker login` first. The registry and namespace are caller-selected, so this
# release path does not replace the sovereign build-from-source path. Signing
# is a separate, operator-invoked human act; this script never handles a key.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"

REGISTRY="${AUTONOMY_REGISTRY:?set AUTONOMY_REGISTRY (for example ghcr.io)}"
NAMESPACE="${AUTONOMY_IMAGE_NAMESPACE:?set AUTONOMY_IMAGE_NAMESPACE}"
RELEASE_TAG="${AUTONOMY_RELEASE_TAG:?set AUTONOMY_RELEASE_TAG}"
LOCK_FILE="${AUTONOMY_IMAGE_LOCK:-$REPO_ROOT/image-lock.env}"

case "$REGISTRY" in
    *[!A-Za-z0-9._:-]*|"") echo "invalid AUTONOMY_REGISTRY" >&2; exit 2 ;;
esac
case "$NAMESPACE" in
    *[!A-Za-z0-9._/-]*|"") echo "invalid AUTONOMY_IMAGE_NAMESPACE" >&2; exit 2 ;;
esac
case "$RELEASE_TAG" in
    *[!A-Za-z0-9._-]*|"") echo "invalid AUTONOMY_RELEASE_TAG" >&2; exit 2 ;;
esac

command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }
PLATFORM="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
[[ "$PLATFORM" =~ ^linux/[a-z0-9]+$ ]] || { echo "could not read which processor this Docker builds for (got '$PLATFORM')" >&2; exit 2; }

# For another processor a BuildKit container builds, which brings its own
# emulation (nothing is registered on this machine), and hands the image to
# this Docker, so everything after the build is the same for both.
build=(docker build)
other=
if [[ -n "${AUTONOMY_PLATFORM:-}" && "$AUTONOMY_PLATFORM" != "$PLATFORM" ]]; then
    case "$AUTONOMY_PLATFORM" in
        linux/amd64|linux/arm64) ;;
        *) echo "invalid AUTONOMY_PLATFORM (linux/amd64 or linux/arm64)" >&2; exit 2 ;;
    esac
    PLATFORM="$AUTONOMY_PLATFORM"
    other=1
    builder="${AUTONOMY_BUILDER:-autonomy-release}"
    docker buildx inspect "$builder" >/dev/null 2>&1 \
        || docker buildx create --name "$builder" --driver docker-container >/dev/null
    build=(docker buildx build --builder "$builder" --platform "$PLATFORM" --load)
fi

# Python flavour of the node image. The default builds FROM python:3.12-slim
# (or AUTONOMY_BASE_IMAGE) with --pull. AUTONOMY_PYTHON=3.14t builds on
# free-threaded CPython 3.14 instead: Docker Hub publishes no such image, so
# the base autonomy-python:3.14t-slim is built here first from
# deploy/Dockerfile.python-freethreaded (with --pull, so its own upstream is
# fresh), and the node build then runs WITHOUT --pull, which would otherwise
# fail with "pull access denied for autonomy-python" (auto-d8jf5.2). Naming
# that base in AUTONOMY_BASE_IMAGE selects the same mode.
FREETHREADED_BASE="autonomy-python:3.14t-slim"
PYTHON_FLAVOUR="${AUTONOMY_PYTHON:-}"
if [[ -z "$PYTHON_FLAVOUR" && "${AUTONOMY_BASE_IMAGE:-}" == "$FREETHREADED_BASE" ]]; then
    PYTHON_FLAVOUR=3.14t
fi
case "${PYTHON_FLAVOUR:-default}" in
    default) ;;
    3.14t)
        if [[ -n "${AUTONOMY_BASE_IMAGE:-}" && "$AUTONOMY_BASE_IMAGE" != "$FREETHREADED_BASE" ]]; then
            echo "AUTONOMY_PYTHON=3.14t builds on $FREETHREADED_BASE; unset AUTONOMY_BASE_IMAGE ($AUTONOMY_BASE_IMAGE)" >&2
            exit 2
        fi
        ;;
    *) echo "invalid AUTONOMY_PYTHON (unset for the default, or 3.14t for free-threaded)" >&2; exit 2 ;;
esac

# The repository the images come from, stamped as org.opencontainers.image.source
# on every image built here. GHCR attaches a package to
# its repository by this label (and a first-time package then inherits the
# repository's visibility instead of being created private, which stopped
# Windows run 6 on 2026-09-27). Optional: a sovereign build may have no
# public repository to name.
SOURCE_URL="${AUTONOMY_IMAGE_SOURCE:-}"
source_label=()
if [[ -n "$SOURCE_URL" ]]; then
    case "$SOURCE_URL" in
        https://*) ;;
        *) echo "AUTONOMY_IMAGE_SOURCE must be an https URL (the repository the images come from)" >&2; exit 2 ;;
    esac
    source_label=(--label "org.opencontainers.image.source=$SOURCE_URL")
fi

base="$REGISTRY/$NAMESPACE"
node_ref="$base/autonomy-node:$RELEASE_TAG"
service_gateway_ref="$base/autonomy-service-gateway:$RELEASE_TAG"

echo "==> Building node image from deploy/Dockerfile"
# Build from a throwaway clean clone. deploy/Dockerfile self-stamps /app/VERSION
# by reading the commit hash + date from the checkout's own .git; a linked
# worktree's .git is a pointer the build can't resolve, so cloning to a
# standalone repo (real .git dir, committed HEAD) lets the release self-stamp
# correctly no matter where this script is run. Uncommitted changes are excluded
# by design — a release is the committed state. The clone keeps the whole
# history: an upgrade moves an installed node from its commit to this one, and
# git refuses to join two histories cut off at different commits ("shallow
# roots are not allowed to be updated"), so a cut-off image can only ever be
# installed fresh.
if [[ "$(git -C "$REPO_ROOT" rev-parse --is-shallow-repository)" != false ]]; then
    echo "this checkout has a cut-off history (git clone --depth); no installed node could be upgraded to a release built from it: git fetch --unshallow" >&2
    exit 2
fi
node_src="$(mktemp -d)"
git clone --quiet --single-branch --no-tags "file://$REPO_ROOT/.git" "$node_src/repo"
if [[ "$PYTHON_FLAVOUR" == 3.14t ]]; then
    echo "==> Building free-threaded base $FREETHREADED_BASE from deploy/Dockerfile.python-freethreaded"
    node_pull=()
    if [[ -n "$other" ]]; then
        # That builder doesn't see this Docker's images: the base goes to it as files.
        docker buildx build --builder "$builder" --platform "$PLATFORM" --pull \
            -f "$node_src/repo/deploy/Dockerfile.python-freethreaded" \
            --output "type=oci,dest=$node_src/base,tar=false" \
            "$node_src/repo"
        base_digest="$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["manifests"][0]["digest"])' "$node_src/base/index.json")"
        node_pull=(--build-context "$FREETHREADED_BASE=oci-layout://$node_src/base@$base_digest")
    else
        docker build --pull \
            -f "$node_src/repo/deploy/Dockerfile.python-freethreaded" \
            -t "$FREETHREADED_BASE" \
            "$node_src/repo"
    fi
    node_base="$FREETHREADED_BASE"
else
    node_pull=(--pull)
    node_base="${AUTONOMY_BASE_IMAGE:-python:3.12-slim}"
fi
node_build=(
    "${build[@]}" "${node_pull[@]}" "${source_label[@]}"
    --build-arg "BASE_IMAGE=$node_base"
    --build-arg WEBRTC=0
    -f "$node_src/repo/deploy/Dockerfile"
    -t "$node_ref"
)
if [[ -n "${AUTONOMY_TAILWIND_URL:-}" ]]; then
    node_build+=(--build-arg "TAILWIND_URL=$AUTONOMY_TAILWIND_URL")
fi
node_build+=("$node_src/repo")
"${node_build[@]}"

echo "==> Building Service gateway image from deploy/Dockerfile.service-gateway"
# The dashboard starts this container itself (docker compose --profile
# service-gateway from /app) whenever a Service is published, so a released
# node needs it in the lock like every other image it runs; without it the
# gateway fails with "No such image" (Windows run 5, 2026-09-27).
"${build[@]}" --pull "${source_label[@]}" \
    -f "$node_src/repo/deploy/Dockerfile.service-gateway" \
    -t "$service_gateway_ref" \
    "$node_src/repo"
rm -rf "$node_src"

refs=("$node_ref" "$service_gateway_ref")
names=(AUTONOMY_NODE_IMAGE AUTONOMY_SERVICE_GATEWAY_IMAGE)

# What the lock says about the processor is read from the images themselves.
for ref in "${refs[@]}"; do
    made="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")"
    [[ "$made" == "$PLATFORM" ]] || { echo "$ref is for $made, not for $PLATFORM" >&2; exit 1; }
done

tmp_lock="$(mktemp "${LOCK_FILE}.tmp.XXXXXX")"
trap 'rm -f "$tmp_lock"' EXIT
{
    printf 'AUTONOMY_IMAGE_LOCK_VERSION=1\n'
    printf 'AUTONOMY_RELEASE_TAG=%s\n' "$RELEASE_TAG"
    # The processors the images are for, separated by spaces.
    # install-published.sh refuses a machine that is not among them.
    printf 'AUTONOMY_PLATFORMS=%s\n' "$made"
    # Absent means the default python:3.12-slim node; readers ignore keys
    # that are not AUTONOMY_*_IMAGE.
    [[ -z "$PYTHON_FLAVOUR" ]] || printf 'AUTONOMY_PYTHON=%s\n' "$PYTHON_FLAVOUR"
} >"$tmp_lock"

for i in "${!refs[@]}"; do
    ref="${refs[$i]}"
    repo="${ref%:*}"
    echo "==> Publishing $ref"
    docker push "$ref"

    digest_ref="$(
        docker image inspect \
            --format '{{range .RepoDigests}}{{println .}}{{end}}' "$ref" |
            awk -v prefix="$repo@sha256:" 'index($0, prefix) == 1 { print; exit }'
    )"
    digest="${digest_ref#"$repo@sha256:"}"
    if [[ "$digest_ref" != "$repo@sha256:$digest" ]] \
        || [[ ! "$digest" =~ ^[0-9a-f]{64}$ ]]; then
        echo "could not resolve an exact pushed digest for $ref" >&2
        exit 1
    fi

    printf '%s=%s\n' "${names[$i]}" "$digest_ref" >>"$tmp_lock"
done

chmod 0644 "$tmp_lock"
mv "$tmp_lock" "$LOCK_FILE"
trap - EXIT
echo "==> Unsigned digest lock written to $LOCK_FILE"

# Every pushed image is now pullable by the digest in the lock, and signing
# works from those digests, so the local release tags only hold disk. A
# release run filled the host disk on 2026-09-27 (auto-ipq3l, operator
# decision D-D). Remove exactly the tags this run pushed, plus dangling
# images and unused build cache. `builder prune` has no -a, so
# cache still in use survives. AUTONOMY_KEEP_PUSHED_IMAGES=1 keeps it all.
if [[ "${AUTONOMY_KEEP_PUSHED_IMAGES:-0}" != "1" ]]; then
    echo "==> Removing the pushed release tags and unused build cache"
    docker rmi "${refs[@]}" >/dev/null || echo "warning: could not remove every pushed tag" >&2
    docker image prune -f >/dev/null || echo "warning: docker image prune failed" >&2
    docker builder prune -f >/dev/null || echo "warning: docker builder prune failed" >&2
fi

# GHCR creates a first-time package PRIVATE, and an installer's anonymous
# pull then fails (Windows run 6, 2026-09-27: autonomy-service-gateway).
# Visibility has no API; the operator changes it in the package settings.
# Probe the anonymous token endpoint for every published repository so the
# release run says which packages an installer cannot reach, at push time.
if [[ "$REGISTRY" == "ghcr.io" ]] && command -v curl >/dev/null 2>&1; then
    private=()
    for ref in "${refs[@]}"; do
        repo="${ref%:*}"; repo="${repo#ghcr.io/}"
        code="$(curl -s -o /dev/null -w '%{http_code}' "https://ghcr.io/token?scope=repository:${repo}:pull" || echo 000)"
        [[ "$code" == "200" ]] || private+=("$repo ($code)")
    done
    if [[ ${#private[@]} -gt 0 ]]; then
        echo "!!! These packages cannot be pulled anonymously; an installer will refuse them:" >&2
        for entry in "${private[@]}"; do echo "    $entry" >&2; done
        echo "    Make each public: https://github.com/orgs/${NAMESPACE%%/*}/packages/container/<package>/settings -> Change visibility -> Public" >&2
    fi
fi
echo "==> An operator must now run deploy/sign-image-lock.sh"

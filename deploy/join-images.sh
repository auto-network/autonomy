#!/usr/bin/env bash
# Join two halves of a release, one built per processor, under one digest per
# image: Docker then picks the half for the machine it runs on.
#
#   deploy/join-images.sh <release tag> <lock of one half> <lock of the other>
#
# Each half is what deploy/publish-images.sh pushed and wrote on a machine of
# that processor (AUTONOMY_RELEASE_TAG="<tag>-amd64" there, "<tag>-arm64" on
# the other), so a half may be built wherever such a machine is. Nothing is
# built here, and nothing is run. The joined lock (AUTONOMY_IMAGE_LOCK) has the
# form of a half's; its processors are read back from the registry. Signing is
# the operator's act afterwards: deploy/sign-image-lock.sh <joined lock>.
#
# Refused: halves of different commits or Pythons, of the same processor, or
# with different images in them, and a release tag that exists. For a release for one processor, sign its half.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ $# -eq 3 ]] || { sed -n '5p' "$0" | sed 's/^# *//' >&2; exit 2; }
RELEASE_TAG="$1"; shift
LOCK_FILE="${AUTONOMY_IMAGE_LOCK:-$(dirname "$SCRIPT_DIR")/image-lock.env}"
case "$RELEASE_TAG" in *[!A-Za-z0-9._-]*|"") echo "invalid release tag" >&2; exit 2 ;; esac
docker buildx version >/dev/null 2>&1 || { echo "docker buildx is required" >&2; exit 2; }

value() { sed -n "s/^$2=//p" "$1"; }        # value <lock> <name>
images() { sed -n 's/^\(AUTONOMY_[A-Z_]*_IMAGE\)=.*/\1/p' "$1"; }
refuse() { echo "not joined: $*" >&2; exit 1; }

for lock in "$@"; do
    [[ -f "$lock" ]] || { echo "lock not found: $lock" >&2; exit 2; }
    [[ "$(value "$lock" AUTONOMY_PLATFORMS)" =~ ^linux/[a-z0-9]+$ ]] || refuse "$lock is not the half of one processor"
    [[ -n "$(value "$lock" AUTONOMY_NODE_IMAGE)" ]] || refuse "$lock names no node image"
    for name in $(images "$lock"); do
        [[ "$(value "$lock" "$name")" =~ ^[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}$ ]] || refuse "$lock: $name is not a digest"
    done
done
[[ "$(value "$1" AUTONOMY_PLATFORMS)" != "$(value "$2" AUTONOMY_PLATFORMS)" ]] || refuse "both halves are for $(value "$1" AUTONOMY_PLATFORMS)"
[[ "$(images "$1")" == "$(images "$2")" ]] || refuse "the halves have different images"
[[ "$(value "$1" AUTONOMY_PYTHON)" == "$(value "$2" AUTONOMY_PYTHON)" ]] || refuse "the halves are built on different Pythons"

# The code inside, read from the image itself. A container is created and never
# started, so the other processor's half can be read here as well.
work="$(mktemp -d)"; container=""
trap '[[ -z "$container" ]] || docker rm -f "$container" >/dev/null 2>&1; rm -rf "$work"' EXIT
commit_in() {  # commit_in <lock>
    local ref platform
    ref="$(value "$1" AUTONOMY_NODE_IMAGE)"; platform="$(value "$1" AUTONOMY_PLATFORMS)"
    docker pull -q --platform "$platform" "$ref" >/dev/null
    [[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")" == "$platform" ]] \
        || refuse "$ref is not for $platform"
    container="$(docker create --platform "$platform" "$ref")"
    docker cp -q "$container:/app/VERSION" "$work/VERSION"
    docker rm -f "$container" >/dev/null; container=""
    commit="$(sed -n 's/^commit=//p' "$work/VERSION")"
    [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || refuse "$ref does not say which commit it is"
}
commit_in "$1"; first="$commit"
commit_in "$2"
[[ "$first" == "$commit" ]] || refuse "the halves are of different commits: $first and $commit"
echo "==> both halves are commit $commit"

{
    printf 'AUTONOMY_IMAGE_LOCK_VERSION=1\n'
    printf 'AUTONOMY_RELEASE_TAG=%s\n' "$RELEASE_TAG"
} >"$work/lock"
# A release's tag is never moved. Asked for every image before the first is joined.
for name in $(images "$1"); do
    repo="$(value "$1" "$name")"; repo="${repo%@*}"
    ! docker buildx imagetools inspect "$repo:$RELEASE_TAG" >/dev/null 2>&1 \
        || refuse "$repo:$RELEASE_TAG exists already; take another release tag"
done
want="$(printf '%s\n%s\n' "$(value "$1" AUTONOMY_PLATFORMS)" "$(value "$2" AUTONOMY_PLATFORMS)" | sort)"
for name in $(images "$1"); do
    a="$(value "$1" "$name")"; b="$(value "$2" "$name")"
    repo="${a%@*}"
    [[ "$repo" == "${b%@*}" ]] || refuse "$name lies in two places: $repo and ${b%@*}"
    echo "==> joining $repo:$RELEASE_TAG"
    docker buildx imagetools create --tag "$repo:$RELEASE_TAG" "$a" "$b" >/dev/null 2>&1 \
        || refuse "the registry did not take $repo:$RELEASE_TAG"
    digest="$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$repo:$RELEASE_TAG")"
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || refuse "no digest for $repo:$RELEASE_TAG"
    # What the registry has under that digest, not what was meant to be there.
    # Attestations have the platform unknown/unknown.
    have="$(docker buildx imagetools inspect \
        --format '{{range .Manifest.Manifests}}{{.Platform.OS}}/{{.Platform.Architecture}}{{println}}{{end}}' "$repo@$digest" \
        | grep -v -e '^unknown/' -e '^$' | sort)"
    [[ "$have" == "$want" ]] || refuse "$repo@$digest holds $(echo $have), not $(echo $want)"
    printf '%s=%s@%s\n' "$name" "$repo" "$digest" >>"$work/images"
done
{
    printf 'AUTONOMY_PLATFORMS=%s\n' "$(echo $have)"
    python="$(value "$1" AUTONOMY_PYTHON)"
    [[ -z "$python" ]] || printf 'AUTONOMY_PYTHON=%s\n' "$python"
    cat "$work/images"
} >>"$work/lock"
install -m 0644 "$work/lock" "$LOCK_FILE"
echo "==> Unsigned lock for $(echo $have) written to $LOCK_FILE"
echo "==> An operator must now run deploy/sign-image-lock.sh"
